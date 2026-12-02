"""方案里的数据计划。只读核对，不造数。没有 data_plan 的旧方案不走这里。"""

import json
import re
from pathlib import Path

from qa_platform.runner.db import QueryError, read_only_query
from qa_platform.runner.preflight import note, record
from qa_platform.runner.sql_grammar import GrammarError, assert_read_only
from qa_platform.store import read_state, timestamp, write_json

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SOURCE_LINE = re.compile(r"^(.+):([0-9]+)$")
EVIDENCE = {"page", "api", "task", "message", "file", "table", "db", "external"}
TABLE_EVIDENCE = {"table", "db"}
PURPOSE = {"require", "expect_absent"}
PREPARE = {"reuse", "page", "sql", "none"}
OPS = {"eq", "ne", "in", "is_null", "range"}
ROW_LIMIT = 50
PAGE_BLOCK = "这一阶段还不能做页面铺垫"
SQL_BLOCK = "测试库 SQL 要等整份计划审批和写入白名单，现在只查询"
HARVEST_VALUE = "使用库里已有数据"
UNCHECKED = "未核验"
_UNSAFE = ("\\", "\n", "\r", "\x00")


def has_data_plan(plan: dict) -> bool:
    return isinstance(plan, dict) and isinstance(plan.get("data_plan"), dict)


def ensure_proposed_data_plan(doc: dict, *, allowed_databases=None) -> None:
    """模型没写 data_plan 时，用已有检查补一份只读复用计划。

    只在提出方案时调用。直接校验旧方案不会进这里。
    """
    if not isinstance(doc, dict) or "data_plan" in doc:
        return
    cases = doc.get("cases") if isinstance(doc.get("cases"), list) else []
    checks = doc.get("checks") if isinstance(doc.get("checks"), list) else []
    if not cases:
        return
    expect = "按用例完成验收"
    for case in cases:
        if isinstance(case, dict) and isinstance(case.get("goal"), str) and case["goal"].strip():
            expect = case["goal"].strip()
            break
    database = ""
    if (
        isinstance(allowed_databases, list)
        and len(allowed_databases) == 1
        and isinstance(allowed_databases[0], str)
        and IDENT.fullmatch(allowed_databases[0])
    ):
        database = allowed_databases[0]
    items: list[dict] = []
    by_check: dict[str, str] = {}
    for check in checks:
        if not isinstance(check, dict):
            continue
        check_id = check.get("id")
        table = check.get("table")
        source = check.get("source")
        pk = check.get("pk") if isinstance(check.get("pk"), list) else []
        column = next((name for name in pk if isinstance(name, str) and IDENT.fullmatch(name)), "")
        if (
            not isinstance(check_id, str) or not check_id or check_id in by_check
            or not isinstance(table, str) or IDENT.fullmatch(table) is None
            or not column
            or not isinstance(source, str) or SOURCE_LINE.fullmatch(source) is None
        ):
            continue
        item_id = f"D{len(items) + 1}"
        item = {
            "id": item_id,
            "acceptance_id": "A1",
            "evidence": "table",
            "purpose": "require",
            "prepare": "reuse",
            "table": table,
            "check_id": check_id,
            "where": [{
                "column": column,
                "op": "eq",
                "value": HARVEST_VALUE,
                "source": source,
            }],
            "needs": [],
            "blockers": [],
        }
        if database:
            item["database"] = database
        items.append(item)
        by_check[check_id] = item_id
    needs_page = any(
        isinstance(case, dict)
        and not (isinstance(case.get("check_id"), str) and case.get("check_id"))
        for case in cases
    )
    page_id = ""
    if needs_page:
        page_id = f"D{len(items) + 1}"
        items.append({
            "id": page_id,
            "acceptance_id": "A1",
            "evidence": "page",
            "purpose": "require",
            "prepare": "none",
            "needs": [],
            "blockers": [],
        })
    if not items:
        return
    doc["data_plan"] = {
        "acceptances": [{"id": "A1", "expect": expect}],
        "items": items,
    }
    for case in cases:
        if not isinstance(case, dict):
            continue
        check_id = case.get("check_id") if isinstance(case.get("check_id"), str) else ""
        if check_id in by_check:
            case["acceptance_id"] = "A1"
            case["data_plan_id"] = by_check[check_id]
        elif page_id and not check_id:
            case["acceptance_id"] = "A1"
            case["data_plan_id"] = page_id


def case_omits_check(doc: dict, case: dict) -> bool:
    """这条用例的证据不是表，方案里就不写 check_id。"""
    if not isinstance(case, dict):
        return False
    item = _items(doc).get(case.get("data_plan_id"))
    if not isinstance(item, dict):
        return False
    return item.get("evidence") in EVIDENCE and item.get("evidence") not in TABLE_EVIDENCE


def case_value_flags(baseline: dict, case: dict) -> tuple[list | None, bool, bool]:
    """返回这条用例能填的值、是不是空结果、是不是没查到。

    expect_absent 查到 0 行是核对通过，不算缺数据。
    """
    saved = baseline.get("test_values") if isinstance(baseline.get("test_values"), dict) else {}
    items = baseline.get("items") if isinstance(baseline.get("items"), dict) else {}
    plan_id = case.get("data_plan_id") if isinstance(case.get("data_plan_id"), str) else ""
    check_id = case.get("check_id") if isinstance(case.get("check_id"), str) else ""
    purpose = ""
    item = items.get(plan_id) if plan_id else None
    if isinstance(item, dict):
        purpose = str(item.get("purpose") or "")
    found = False
    real = None
    if plan_id and plan_id in saved:
        real = saved.get(plan_id)
        found = True
    elif check_id and check_id in saved:
        real = saved.get(check_id)
        found = True
    values = real if isinstance(real, list) else None
    absent_ok = purpose == "expect_absent"
    empty_data = isinstance(values, list) and not values and not absent_ok
    unqueried = (
        not found
        and not absent_ok
        and bool(saved)
        and bool(check_id)
        and check_id not in saved
        and (not plan_id or plan_id not in saved)
    )
    return values, empty_data, unqueried


def validate_data_plan(
    doc: dict,
    *,
    material_files=None,
    allowed_databases=None,
    requirement: str = "",
    table_columns=None,
    index_paths=None,
) -> list[str]:
    """新方案才调用。旧方案没有 data_plan，不经过这里。"""
    errors: list[str] = []
    plan = doc.get("data_plan")
    if not isinstance(plan, dict):
        return ["data_plan 必须是对象"]
    acceptances = plan.get("acceptances")
    items = plan.get("items")
    if not isinstance(acceptances, list) or not acceptances:
        errors.append("data_plan.acceptances 至少一条")
        acceptances = []
    if not isinstance(items, list) or not items:
        errors.append("data_plan.items 至少一条")
        items = []
    acceptance_ids: set[str] = set()
    for item in acceptances:
        if not isinstance(item, dict):
            errors.append("验收点必须是对象")
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id or item_id in acceptance_ids:
            errors.append("验收点 id 必须唯一且非空")
        else:
            acceptance_ids.add(item_id)
        expect = item.get("expect")
        label = item_id if isinstance(item_id, str) and item_id else "未命名"
        if not isinstance(expect, str) or not expect.strip():
            errors.append(f"验收点「{label}」要有 expect")
    known_columns = _column_index(table_columns)
    paths = index_paths if isinstance(index_paths, set) else set()
    item_by_id: dict[str, dict] = {}
    seen_items: set[str] = set()
    seen_checks: set[str] = set()
    checks = {
        check.get("id"): check
        for check in (doc.get("checks") or [])
        if isinstance(check, dict) and isinstance(check.get("id"), str) and check.get("id")
    }
    for item in items:
        if not isinstance(item, dict):
            errors.append("数据计划里的每一条必须是对象")
            continue
        item_id = item.get("id")
        label = item_id if isinstance(item_id, str) and item_id else "未命名"
        if not isinstance(item_id, str) or not item_id or item_id in seen_items:
            errors.append("数据计划 id 必须唯一且非空")
        else:
            seen_items.add(item_id)
            item_by_id[item_id] = item
        acceptance_id = item.get("acceptance_id")
        if not isinstance(acceptance_id, str) or acceptance_id not in acceptance_ids:
            errors.append(f"数据计划「{label}」的 acceptance_id 对不上验收点")
        evidence = item.get("evidence")
        if evidence not in EVIDENCE:
            errors.append(
                f"数据计划「{label}」的 evidence 只能是 page、api、task、message、file、table、external"
            )
        purpose = item.get("purpose")
        if purpose not in PURPOSE:
            errors.append(f"数据计划「{label}」的 purpose 只能是 require 或 expect_absent")
        prepare = item.get("prepare")
        if prepare not in PREPARE:
            errors.append(f"数据计划「{label}」的 prepare 只能是 reuse、page、sql、none")
        if "min_rows" in item and purpose == "require":
            minimum = item.get("min_rows")
            if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
                errors.append(f"数据计划「{label}」的 min_rows 必须是大于等于 1 的整数")
        blockers = item.get("blockers", [])
        if not isinstance(blockers, list) or any(not isinstance(text, str) or not text.strip() for text in blockers):
            errors.append(f"数据计划「{label}」的 blockers 必须是字符串数组")
            blockers = []
        errors.extend(_relation_errors(label, item))
        table_item = evidence in TABLE_EVIDENCE
        where = item.get("where", [])
        if not table_item:
            errors.extend(_need_errors(
                label, item.get("needs", []),
                requirement=requirement, material_files=material_files, index_paths=paths,
            ))
            if where:
                errors.append(f"数据计划「{label}」不查表，不要写 where")
            if item.get("check_id"):
                errors.append(f"数据计划「{label}」不查表，不要写 check_id")
            continue
        table = item.get("table")
        if not isinstance(table, str) or IDENT.fullmatch(table) is None:
            errors.append(f"数据计划「{label}」的 table 必须是标识符")
            table = ""
        check_id = item.get("check_id")
        check = checks.get(check_id) if isinstance(check_id, str) else None
        if not isinstance(check_id, str) or not check_id or check is None:
            errors.append(f"数据计划「{label}」查表要写 check_id，并指向 checks")
        elif check_id in seen_checks:
            errors.append(f"数据计划「{label}」的 check_id 和别的计划重复")
        else:
            seen_checks.add(check_id)
            if table and check.get("table") != table:
                errors.append(f"数据计划「{label}」的 table 要和检查「{check_id}」一致")
        _adopt_traceable_source(
            item, check if isinstance(check, dict) else None,
            requirement=requirement, material_files=material_files, index_paths=paths,
        )
        errors.extend(_need_errors(
            label, item.get("needs", []),
            requirement=requirement, material_files=material_files, index_paths=paths,
        ))
        if prepare in {"reuse", "none"}:
            if not isinstance(where, list) or not where:
                errors.append(f"数据计划「{label}」查表要写 where")
        if "database" in item or (isinstance(check, dict) and "database" in check):
            named = item.get("database", check.get("database") if isinstance(check, dict) else None)
            if allowed_databases is not None and named not in allowed_databases:
                errors.append(f"数据计划「{label}」的库不在允许名单里")
        elif (
            table_item
            and prepare in {"reuse", "none"}
            and isinstance(allowed_databases, list)
            and len(allowed_databases) != 1
        ):
            errors.append(f"数据计划「{label}」要写 database")
        if isinstance(where, list):
            live = known_columns.get(table) if table else None
            harvest = purpose == "require" and prepare in {"reuse", "none"}
            for clause in where:
                errors.extend(_where_errors(
                    label, clause,
                    table=table,
                    live=live,
                    requirement=requirement,
                    material_files=material_files,
                    index_paths=paths,
                    harvest=harvest,
                ))
    for case in doc.get("cases") or []:
        if not isinstance(case, dict):
            continue
        case_id = case.get("id") if isinstance(case.get("id"), str) and case.get("id") else "未命名"
        acceptance_id = case.get("acceptance_id")
        if not isinstance(acceptance_id, str) or acceptance_id not in acceptance_ids:
            errors.append(f"用例「{case_id}」要有 acceptance_id")
        plan_id = case.get("data_plan_id")
        item = item_by_id.get(plan_id) if isinstance(plan_id, str) else None
        if not isinstance(plan_id, str) or not plan_id or item is None:
            errors.append(f"用例「{case_id}」要有 data_plan_id")
            continue
        if item.get("evidence") in TABLE_EVIDENCE and case.get("check_id") != item.get("check_id"):
            errors.append(f"用例「{case_id}」的 check_id 要和数据计划「{plan_id}」一致")
        blockers = item.get("blockers") if isinstance(item.get("blockers"), list) else []
        if blockers and _has_steps(case):
            errors.append(f"数据计划「{plan_id}」有阻断，不能写成可执行用例")
    return errors


def compile_select(
    item: dict,
    check: dict | None,
    *,
    table: str,
    columns: list[str],
    extra_where: list | None = None,
    include: list | None = None,
) -> str:
    """用白名单运算符拼一条 SELECT。不执行模型写的 SQL。

    结果里只取用例要填的那一列。needs 里能编译的条件只进 WHERE，不改原计划。
    """
    if IDENT.fullmatch(table) is None:
        raise ValueError(f"数据计划「{_id(item)}」的 table 必须是标识符")
    where_sql: list[str] = []
    clauses = [clause for clause in (item.get("where") or []) if isinstance(clause, dict)]
    for clause in extra_where or []:
        if isinstance(clause, dict):
            clauses.append(clause)
    known = set(columns)
    for clause in clauses:
        column = clause.get("column")
        op = clause.get("op")
        if not isinstance(column, str) or IDENT.fullmatch(column) is None or column not in known:
            raise ValueError(f"数据计划「{_id(item)}」的列 {column} 不在表 {table} 里")
        if op not in OPS:
            raise ValueError(f"数据计划「{_id(item)}」的运算符只能是 eq、ne、in、is_null、range")
        where_sql.append(_clause_sql(item, column, op, clause))
    identifier = _identifier_column(item, check)
    selected = [identifier] if identifier in known else []
    if not selected:
        for clause in clauses:
            column = clause.get("column")
            if isinstance(column, str) and column in known and column not in selected:
                selected.append(column)
    if include:
        for column in include:
            if isinstance(column, str) and column in known and column not in selected:
                selected.append(column)
    if not selected:
        raise ValueError(f"数据计划「{_id(item)}」没有可查询的列")
    if not where_sql:
        raise ValueError(f"数据计划「{_id(item)}」查表要写 where")
    chosen = ", ".join(f"`{column}`" for column in selected)
    sql = f"SELECT {chosen} FROM `{table}` WHERE {' AND '.join(where_sql)} LIMIT {ROW_LIMIT}"
    try:
        assert_read_only(sql)
    except GrammarError as exc:
        raise ValueError("数据库只能查询") from exc
    return sql


def assess_items(plan: dict, *, allowed: list[str], columns_for, query) -> dict:
    """逐条核对。缺数据只记在这一条上，不把整次运行判成没有策略。"""
    described: dict[str, dict] = {}
    test_values: dict[str, list] = {}
    select_sql: dict[str, str] = {}
    stamp = timestamp()
    checks = {
        check.get("id"): check
        for check in (plan.get("checks") or [])
        if isinstance(check, dict) and isinstance(check.get("id"), str)
    }
    for item in _plan_items(plan):
        item_id = _id(item)
        purpose = item.get("purpose") if item.get("purpose") in PURPOSE else ""
        evidence = item.get("evidence")
        prepare = item.get("prepare")
        base = _assessment(item, purpose=purpose, evidence=evidence, prepare=prepare)
        described[item_id] = base
        blockers = [text.strip() for text in (item.get("blockers") or []) if isinstance(text, str) and text.strip()]
        if blockers:
            base["status"] = "blocked"
            base["reason"] = "；".join(blockers)
            continue
        if prepare == "page":
            base["status"] = "blocked"
            base["reason"] = PAGE_BLOCK
            continue
        if prepare == "sql":
            base["status"] = "blocked"
            base["reason"] = SQL_BLOCK
            continue
        if evidence not in TABLE_EVIDENCE:
            continue
        check = checks.get(item.get("check_id"))
        database = _database(item, check if isinstance(check, dict) else None, allowed)
        table = item.get("table") if isinstance(item.get("table"), str) else ""
        if not database or IDENT.fullmatch(table or "") is None:
            base["status"] = "blocked"
            base["reason"] = (
                f"数据计划「{item_id}」的库不在允许名单里"
                if not database
                else f"数据计划「{item_id}」的 table 必须是标识符"
            )
            continue
        try:
            live = columns_for(database, table)
        except (QueryError, OSError, ValueError) as exc:
            base["status"] = "blocked"
            base["reason"] = str(exc) or "查询失败"
            continue
        resolved, names = _live_table(live, table)
        if not names:
            base["status"] = "blocked"
            base["reason"] = f"数据计划「{item_id}」的表 {table} 在库里不存在"
            continue
        missing = [
            clause.get("column")
            for clause in (item.get("where") or [])
            if isinstance(clause, dict) and clause.get("column") not in names
        ]
        if missing:
            base["status"] = "blocked"
            base["reason"] = f"数据计划「{item_id}」的列 {'、'.join(str(column) for column in missing)} 不在表 {resolved} 里"
            continue
        extra, compiled, pending = _classify_needs(item, names)
        try:
            sql = compile_select(
                item,
                check if isinstance(check, dict) else None,
                table=resolved,
                columns=names,
                extra_where=extra,
            )
        except ValueError as exc:
            base["status"] = "blocked"
            base["reason"] = str(exc)
            continue
        base["sql"] = sql
        select_sql[item_id] = sql
        try:
            rows = query(database, sql)
        except (QueryError, OSError, ValueError) as exc:
            base["status"] = "blocked"
            base["reason"] = str(exc) or "查询失败"
            continue
        if not isinstance(rows, list):
            rows = []
        base["row_count"] = len(rows)
        base["queried_at"] = stamp
        if purpose == "expect_absent":
            if rows:
                base["status"] = "blocked"
                base["reason"] = (
                    f"数据计划「{item_id}」预期没有匹配行，{resolved} 上还有 {len(rows)} 行。这一条还不能跑。"
                )
            else:
                _settle_needs(base, compiled, pending)
                _remember_values(test_values, item, [])
            continue
        values = _row_values(rows, item, check if isinstance(check, dict) else None)
        minimum = item.get("min_rows")
        if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
            minimum = 1
        if len(rows) < minimum:
            base["status"] = "blocked"
            base["reason"] = (
                f"数据计划「{item_id}」没有查到行：{resolved} 上 {_where_text(item)}。这一条还不能跑。"
            )
            continue
        _settle_needs(base, compiled, pending)
        base["values"] = values
        _remember_values(test_values, item, values)
    return {
        "strategy": "data_plan",
        "items": described,
        "test_values": test_values,
        "select_sql": select_sql,
        "queried_at": stamp,
    }


def assign_leases(run_dir: Path, plan: dict, document: dict, query, columns_for) -> dict:
    """分配前再核对一遍，并把还对得上的业务对象占住。占不到就换下一条。"""
    _fill_leases(run_dir, plan, document, query, columns_for, refreshing=False)
    return document


def refresh_leases(run_dir: Path, plan: dict, document: dict, query, columns_for) -> str:
    """关键提交前再核对。变了就释放并重新检索。返回空字符串表示可以沿用。"""
    return _fill_leases(run_dir, plan, document, query, columns_for, refreshing=True)


def recheck_before_submit(run_dir: Path, case: dict, query, *, columns_for=None) -> str:
    """提交前核对这条用例占着的对象。没有占用记录就不动它。"""
    document = _read_baseline(run_dir)
    holds = document.get("leases") if isinstance(document, dict) else None
    if not isinstance(holds, list) or not any(isinstance(item, dict) and item.get("status") == "held" for item in holds):
        return ""
    plan_id = case.get("data_plan_id") if isinstance(case, dict) and isinstance(case.get("data_plan_id"), str) else ""
    check_id = case.get("check_id") if isinstance(case, dict) and isinstance(case.get("check_id"), str) else ""
    relevant = [
        item for item in holds
        if isinstance(item, dict) and item.get("status") == "held"
        and (item.get("item_id") == plan_id or (check_id and item.get("check_id") == check_id))
    ]
    if not relevant:
        return ""
    from qa_platform.runner.baseline import _load_plan

    plan = _load_plan(run_dir) or {}
    if columns_for is None:
        if query is None:
            return "分配前没有核对到这条数据，未提交"
        columns_for = _columns_using(query)
    try:
        result = refresh_leases(run_dir, plan, document, query, columns_for)
    except (QueryError, OSError, ValueError):
        return "分配前没有核对到这条数据，未提交"
    write_json(run_dir / "baseline.json", document)
    return result


def ensure_assessed(run_dir: Path, *, executor=None) -> int:
    """批准后的新方案按数据计划核对。有能跑的用例就返回 0，整次都没有就阻塞。"""
    from qa_platform.runner.baseline import _load_plan

    state = read_state(run_dir)
    plan = _load_plan(run_dir) or {}
    state["stage"] = "baseline"
    state["review"] = None
    write_json(run_dir / "state.json", state)
    allowed = [item for item in state.get("allowed_databases") or [] if isinstance(item, str)]
    existing = _read_baseline(run_dir)
    if isinstance(existing, dict) and existing.get("strategy") == "data_plan" and isinstance(existing.get("items"), dict):
        document = existing
        if isinstance(document.get("leases"), list) and document["leases"]:
            columns_for, query = _schema_readers(run_dir, allowed, executor)
            refresh_leases(run_dir, plan, document, query, columns_for)
            write_json(run_dir / "baseline.json", document)
    else:
        columns_for, query = _schema_readers(run_dir, allowed, executor)
        note(run_dir, step="基线", basis="正在按数据计划做只读核对")
        document = assess_items(plan, allowed=allowed, columns_for=columns_for, query=query)
        assign_leases(run_dir, plan, document, query, columns_for)
        write_json(run_dir / "baseline.json", document)
        held = [
            item for item in (document.get("leases") or [])
            if isinstance(item, dict) and item.get("status") == "held"
        ]
        if held:
            note(run_dir, step="基线", basis=f"已占用 {len(held)} 条数据")
    ready, blocked = _split_cases(plan, document)
    _write_blocked(run_dir, blocked)
    if ready:
        if blocked:
            brief = "、".join(case_id for case_id, _reason in blocked)
            note(run_dir, step="基线", basis=f"能跑的用例继续。已单独阻塞：{brief}")
        else:
            note(run_dir, step="基线", basis="数据计划核对过了，开始执行")
        return 0
    reasons = [reason for _case_id, reason in blocked if reason]
    basis = "；".join(dict.fromkeys(reasons)) or "没有可以执行的用例"
    fresh = read_state(run_dir)
    fresh["stop_reason"] = "baseline"
    write_json(run_dir / "state.json", fresh)
    record(run_dir, exit_code=2, event_status="阻塞", basis=basis, step="基线")
    return 2


def _schema_readers(run_dir: Path, allowed: list[str], executor):
    from qa_platform.runner.baseline import _column_sql, _schema_sql, choose_table

    def columns_for(database: str, table: str):
        found = read_only_query(
            database, _schema_sql(database, table),
            allowed=allowed, run_dir=run_dir, executor=executor,
        )
        chosen = choose_table(table, found)
        if not chosen:
            return None
        rows = read_only_query(
            database, _column_sql(database, chosen),
            allowed=allowed, run_dir=run_dir, executor=executor,
        )
        names = [str(row.get("COLUMN_NAME") or "") for row in rows if row.get("COLUMN_NAME")]
        if not names:
            return None
        return {"table": chosen, "columns": names}

    def query(database: str, sql: str):
        return read_only_query(
            database, sql, allowed=allowed, run_dir=run_dir, executor=executor,
        )

    return columns_for, query


def _columns_using(query):
    from qa_platform.runner.baseline import _column_sql, _schema_sql, choose_table

    def columns_for(database: str, table: str):
        found = query(database, _schema_sql(database, table))
        if not isinstance(found, list):
            return None
        chosen = choose_table(table, found)
        if not chosen:
            return None
        rows = query(database, _column_sql(database, chosen))
        if not isinstance(rows, list):
            return None
        names = [str(row.get("COLUMN_NAME") or "") for row in rows if isinstance(row, dict) and row.get("COLUMN_NAME")]
        if not names:
            return None
        return {"table": chosen, "columns": names}

    return columns_for


def _fill_leases(run_dir: Path, plan: dict, document: dict, query, columns_for, *, refreshing: bool) -> str:
    from qa_platform.runner.lease import HELD, business_id as clean_id
    from qa_platform.runner.lease import claim, release, root_for, run_identity, scope_of, write_ledger

    state = read_state(run_dir)
    scope = scope_of(state)
    run_id = run_identity(run_dir)
    root = root_for(run_dir)
    allowed = [item for item in state.get("allowed_databases") or [] if isinstance(item, str)]
    checks = {
        check.get("id"): check
        for check in (plan.get("checks") or [])
        if isinstance(check, dict) and isinstance(check.get("id"), str)
    }
    items = document.get("items") if isinstance(document.get("items"), dict) else {}
    test_values = document.get("test_values") if isinstance(document.get("test_values"), dict) else {}
    document["items"] = items
    document["test_values"] = test_values
    previous = [
        record for record in (document.get("leases") or [])
        if isinstance(record, dict) and record.get("status") == HELD
    ]
    outcome = ""
    holds = []
    for plan_item in _plan_items(plan):
        item_id = _id(plan_item)
        base = items.get(item_id)
        if not isinstance(base, dict) or base.get("status") != "ready":
            continue
        if base.get("purpose") == "expect_absent" or base.get("evidence") not in TABLE_EVIDENCE:
            continue
        values = [text for raw in (base.get("values") or []) if (text := clean_id(raw))]
        owned = [record for record in previous if record.get("item_id") == item_id]
        if not values and not owned:
            continue
        check = checks.get(plan_item.get("check_id"))
        check = check if isinstance(check, dict) else None
        try:
            ctx = _lease_context(plan_item, check, allowed, columns_for)
        except (QueryError, OSError, ValueError) as exc:
            outcome = _block_lease_item(base, test_values, plan_item, str(exc) or "查询失败", outcome, refreshing)
            continue
        if ctx is None:
            continue
        if refreshing and owned:
            candidates = [str(record.get("business_id") or "") for record in owned]
        else:
            candidates = values
        owned_by_id = {str(record.get("business_id") or ""): record for record in owned}
        kept, item_holds, flags = _take_candidates(
            plan_item, check, base, ctx, candidates, owned_by_id, query, scope, run_id, root,
        )
        if flags.get("error"):
            outcome = _block_lease_item(base, test_values, plan_item, flags["error"], outcome, refreshing)
            continue
        if len(kept) < _minimum(plan_item):
            exclude = set(candidates)
            try:
                more = _more_ids(query, base, plan_item, check, ctx["database"], exclude)
                extra_kept, extra_holds, extra_flags = _take_candidates(
                    plan_item, check, base, ctx, more, {}, query, scope, run_id, root,
                )
            except (QueryError, OSError, ValueError) as exc:
                outcome = _block_lease_item(base, test_values, plan_item, str(exc) or "查询失败", outcome, refreshing)
                continue
            kept.extend(extra_kept)
            item_holds.extend(extra_holds)
            flags["busy"] = flags.get("busy") or extra_flags.get("busy")
            flags["changed"] = flags.get("changed") or extra_flags.get("changed")
            if extra_flags.get("error"):
                outcome = _block_lease_item(base, test_values, plan_item, extra_flags["error"], outcome, refreshing)
                continue
        if flags.get("changed"):
            outcome = outcome or "这条数据已经变化，已释放并重新检索，未提交"
        if len(kept) < _minimum(plan_item):
            if flags.get("changed"):
                reason = f"数据计划「{item_id}」的数据已经变化，没有可替换的候选。这一条还不能跑。"
            elif flags.get("busy"):
                reason = f"数据计划「{item_id}」正在被别的运行占用。这一条还不能跑。"
                outcome = outcome or "这条数据正在被别的运行占用，未提交"
            else:
                reason = (
                    f"数据计划「{item_id}」没有查到行：{ctx['table']} 上 {_where_text(plan_item)}。这一条还不能跑。"
                )
            _block_lease_item(base, test_values, plan_item, reason, outcome, refreshing)
            continue
        base["values"] = kept
        _remember_values(test_values, plan_item, kept)
        holds.extend(item_holds)
    kept_keys = {(item.get("object_type"), item.get("business_id")) for item in holds}
    for record in previous:
        key = (record.get("object_type"), record.get("business_id"))
        if key in kept_keys:
            continue
        release(
            root,
            system=str(record.get("system") or ""),
            tenant=str(record.get("tenant") or ""),
            store_id=str(record.get("store_id") or ""),
            object_type=str(record.get("object_type") or ""),
            business_id=str(record.get("business_id") or ""),
            run_id=run_id,
        )
    document["leases"] = holds
    write_ledger(run_dir, holds)
    return outcome


def _block_lease_item(base: dict, test_values: dict, plan_item: dict, reason: str, outcome: str, refreshing: bool) -> str:
    base["status"] = "blocked"
    base["reason"] = reason
    base["values"] = []
    _remember_values(test_values, plan_item, [])
    if refreshing and "变化" in reason and not outcome:
        return "这条数据已经变化，已释放并重新检索，未提交"
    if refreshing and "占用" in reason and not outcome:
        return "这条数据正在被别的运行占用，未提交"
    return outcome


def _lease_context(plan_item: dict, check: dict | None, allowed: list[str], columns_for):
    database = _database(plan_item, check, allowed)
    table = plan_item.get("table") if isinstance(plan_item.get("table"), str) else ""
    if not database or IDENT.fullmatch(table or "") is None:
        return None
    live = columns_for(database, table)
    resolved, names = _live_table(live, table)
    if not names or IDENT.fullmatch(resolved) is None:
        return None
    identifier = _identifier_column(plan_item, check)
    if identifier not in names:
        return None
    shown = [identifier]
    if isinstance(check, dict) and isinstance(check.get("state_field"), str):
        field = check["state_field"]
        if field != identifier and field in names and IDENT.fullmatch(field):
            shown.append(field)
    return {"database": database, "table": resolved, "columns": names, "identifier": identifier, "shown": shown}


def _take_candidates(plan_item, check, base, ctx, candidates, owned_by_id, query, scope, run_id, root):
    from qa_platform.runner.lease import HELD, business_id as clean_id, claim

    kept = []
    holds = []
    flags = {"busy": False, "changed": False, "error": ""}
    seen = set()
    item_id = _id(plan_item)
    check_id = plan_item.get("check_id") if isinstance(plan_item.get("check_id"), str) else ""
    for raw in candidates:
        ident = clean_id(raw)
        if not ident or ident in seen:
            continue
        seen.add(ident)
        try:
            current = _snapshot(query, plan_item, check, ctx, ident)
        except (QueryError, OSError, ValueError) as exc:
            flags["error"] = str(exc) or "查询失败"
            return kept, holds, flags
        previous = owned_by_id.get(ident)
        if current is None or (previous and not _same_state(previous.get("pre_state"), current)):
            flags["changed"] = True
            continue
        record = claim(
            root,
            system=scope["system"],
            tenant=scope["tenant"],
            store_id=scope["store_id"],
            object_type=ctx["table"],
            business_id=ident,
            run_id=run_id,
            pre_state=current,
        )
        if record.get("run_id") != run_id or record.get("status") != HELD:
            flags["busy"] = True
            continue
        kept.append(ident)
        holds.append({
            **record,
            "item_id": item_id,
            "check_id": check_id,
            "database": ctx["database"],
        })
    return kept, holds, flags


def _snapshot(query, plan_item, check, ctx, business_id: str):
    sql = compile_select(
        plan_item,
        check,
        table=ctx["table"],
        columns=ctx["columns"],
        extra_where=[{"column": ctx["identifier"], "op": "eq", "value": business_id}],
        include=ctx["shown"],
    )
    rows = query(ctx["database"], sql)
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return None
    frozen = {}
    for column in ctx["shown"]:
        raw = rows[0].get(column)
        frozen[column] = "" if raw is None else str(raw).strip()
    return frozen


def _more_ids(query, base, plan_item, check, database: str, exclude: set[str]) -> list[str]:
    sql = base.get("sql") if isinstance(base, dict) else ""
    if not isinstance(sql, str) or not sql.strip():
        return []
    rows = query(database, sql)
    if not isinstance(rows, list):
        return []
    found = []
    for text in _row_values(rows, plan_item, check):
        if text in exclude or text in found:
            continue
        found.append(text)
    return found


def _same_state(previous, current) -> bool:
    if not isinstance(previous, dict) or not previous or not isinstance(current, dict):
        return False
    for key, value in previous.items():
        if str(current.get(key) or "").strip() != str(value or "").strip():
            return False
    return True


def _minimum(item: dict) -> int:
    minimum = item.get("min_rows")
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
        return 1
    return minimum


def _items(doc: dict) -> dict[str, dict]:
    plan = doc.get("data_plan") if isinstance(doc.get("data_plan"), dict) else {}
    found = {}
    for item in plan.get("items") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item.get("id"):
            found[item["id"]] = item
    return found


def _plan_items(plan: dict) -> list[dict]:
    data = plan.get("data_plan") if isinstance(plan.get("data_plan"), dict) else {}
    return [item for item in (data.get("items") or []) if isinstance(item, dict)]


def _id(item: dict) -> str:
    item_id = item.get("id")
    return item_id if isinstance(item_id, str) and item_id else "未命名"


def _column_index(table_columns) -> dict[str, set[str]]:
    found = {}
    if not isinstance(table_columns, dict):
        return found
    for table, columns in table_columns.items():
        if not isinstance(table, str):
            continue
        if isinstance(columns, set):
            found[table] = set(columns)
        elif isinstance(columns, (list, tuple)):
            found[table] = {column for column in columns if isinstance(column, str)}
    return found


def _need_errors(label: str, needs, *, requirement: str, material_files, index_paths: set[str]) -> list[str]:
    if needs is None:
        return []
    if not isinstance(needs, list):
        return [f"数据计划「{label}」的 needs 必须是数组"]
    errors = []
    for need in needs:
        if not isinstance(need, dict):
            errors.append(f"数据计划「{label}」的 needs 要写 text 和 source")
            continue
        text = need.get("text")
        if not isinstance(text, str) or not text.strip():
            errors.append(f"数据计划「{label}」的 needs 要写 text 和 source")
        errors.extend(_source_errors(
            label, need.get("source"),
            requirement=requirement, material_files=material_files, index_paths=index_paths,
        ))
    return errors


def _where_errors(label, clause, *, table: str, live, requirement, material_files, index_paths, harvest: bool = False) -> list[str]:
    if not isinstance(clause, dict):
        return [f"数据计划「{label}」的 where 必须是对象"]
    errors = []
    column = clause.get("column")
    if not isinstance(column, str) or IDENT.fullmatch(column) is None:
        errors.append(f"数据计划「{label}」的列名必须是标识符")
        column = ""
    op = clause.get("op")
    if op not in OPS:
        errors.append(f"数据计划「{label}」的运算符只能是 eq、ne、in、is_null、range")
    elif column:
        errors.extend(_value_errors(label, column, op, clause.get("value"), clause, harvest=harvest))
    if column and isinstance(live, set) and column not in live:
        shown = table or "该表"
        errors.append(f"数据计划「{label}」的列 {column} 不在表 {shown} 里")
    if "source" not in clause or clause.get("source") in (None, ""):
        errors.append(f"数据计划「{label}」的条件 {column or '未命名'} 没有来源")
    else:
        errors.extend(_source_errors(
            label, clause.get("source"),
            requirement=requirement, material_files=material_files, index_paths=index_paths,
        ))
    return errors


def _value_errors(label: str, column: str, op: str, value, clause: dict, *, harvest: bool = False) -> list[str]:
    if harvest and _harvest_clause(op, value, clause):
        return []
    if op == "is_null":
        if "value" in clause and value is not None:
            return [f"数据计划「{label}」的条件 {column} 不要写值"]
        return []
    if op == "range":
        if not isinstance(value, dict):
            return [f"数据计划「{label}」的条件 {column} 要写起止"]
        start = value.get("start")
        end = value.get("end")
        if start in (None, "") and end in (None, ""):
            return [f"数据计划「{label}」的条件 {column} 要写起止"]
        errors = []
        for bound in (start, end):
            if bound in (None, ""):
                continue
            if not isinstance(bound, str) or any(char in bound for char in _UNSAFE):
                errors.append(f"数据计划「{label}」的条件值不能包含反斜杠或换行")
        return errors
    if op == "in":
        if not isinstance(value, list) or not value:
            return [f"数据计划「{label}」的条件 {column} 要有字符串值"]
        if any(not isinstance(item, str) or not item or any(char in item for char in _UNSAFE) for item in value):
            return [f"数据计划「{label}」的条件值不能包含反斜杠或换行"]
        return []
    if not isinstance(value, str) or not value or any(char in value for char in _UNSAFE):
        if not isinstance(value, str) or not value:
            return [f"数据计划「{label}」的条件 {column} 要有字符串值"]
        return [f"数据计划「{label}」的条件值不能包含反斜杠或换行"]
    return []


def _harvests(item: dict) -> bool:
    return item.get("purpose") == "require" and item.get("prepare") in {"reuse", "none"}


def _harvest_clause(op: str, value, clause: dict) -> bool:
    """没有具体单号时，只要求这一列有值。expect_absent、ne、range 仍要真值。"""
    if not isinstance(clause, dict):
        return False
    if op == "eq":
        return "value" not in clause or value in (None, "", HARVEST_VALUE)
    if op == "in":
        return "value" not in clause or value in (None, "", []) or value == [HARVEST_VALUE]
    return False


def _usable_line(check, *, requirement: str, material_files, index_paths: set[str]) -> str:
    if not isinstance(check, dict):
        return ""
    source = check.get("source")
    if not isinstance(source, str) or SOURCE_LINE.fullmatch(source) is None:
        return ""
    if _source_errors(
        "来源", source,
        requirement=requirement, material_files=material_files, index_paths=index_paths,
    ):
        return ""
    return source


def _should_adopt(source, *, requirement: str, material_files, index_paths: set[str]) -> bool:
    """需求原句不在正文里，或 path 对不上本次材料时，改用检查上已经对上的行。"""
    if not isinstance(source, str) or not source.strip():
        return False
    if source.startswith("requirement:"):
        quote = source[len("requirement:"):].strip()
        return not quote or quote not in (requirement or "")
    if SOURCE_LINE.fullmatch(source) is None:
        return False
    problems = _source_errors(
        "来源", source,
        requirement=requirement, material_files=material_files, index_paths=index_paths,
    )
    return any("不在本次材料里" in item for item in problems)


def _adopt_traceable_source(item: dict, check, *, requirement: str, material_files, index_paths: set[str]) -> None:
    fallback = _usable_line(
        check, requirement=requirement, material_files=material_files, index_paths=index_paths,
    )
    if not fallback:
        return
    for key in ("where", "needs"):
        entries = item.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("source") == fallback:
                continue
            if _should_adopt(
                entry.get("source"),
                requirement=requirement, material_files=material_files, index_paths=index_paths,
            ):
                entry["source"] = fallback


def _source_errors(label: str, source, *, requirement: str, material_files, index_paths: set[str]) -> list[str]:
    if not isinstance(source, str) or not source.strip():
        return [f"数据计划「{label}」的来源要写成 requirement:需求原句 或 path:line"]
    if source.startswith("requirement:"):
        quote = source[len("requirement:"):].strip()
        if not quote or quote not in (requirement or ""):
            return [f"数据计划「{label}」的来源不在需求正文里"]
        return []
    match = SOURCE_LINE.fullmatch(source)
    if not match:
        return [f"数据计划「{label}」的来源要写成 requirement:需求原句 或 path:line"]
    path = match.group(1)
    if material_files is not None and path not in material_files and path not in index_paths:
        return [f"数据计划「{label}」的来源路径不在本次材料里"]
    return []


def _has_steps(case: dict) -> bool:
    steps = case.get("steps")
    return isinstance(steps, list) and any(isinstance(step, dict) for step in steps)


def _assessment(item: dict, *, purpose: str, evidence, prepare) -> dict:
    """先把条件和关联记成未核验。查通之后再改已编译的 needs。"""
    return {
        "status": "ready",
        "reason": "",
        "purpose": purpose,
        "evidence": evidence if isinstance(evidence, str) else "",
        "prepare": prepare if isinstance(prepare, str) else "",
        "sources": _cited_sources(item),
        "needs_checked": [],
        "needs_unchecked": _unchecked_needs(item),
        "relations": _registered_relations(item),
        "sql": "",
        "row_count": 0,
        "values": [],
    }


def _unchecked_needs(item: dict) -> list[dict]:
    needs = item.get("needs")
    if not isinstance(needs, list):
        return []
    found = []
    for need in needs:
        if isinstance(need, dict):
            found.append(_need_view(need, checked=False))
        else:
            found.append({"text": "", "source": "", "reason": UNCHECKED})
    return found


def _settle_needs(base: dict, compiled: list[dict], pending: list[dict]) -> None:
    base["needs_checked"] = [_need_view(need, checked=True) for need in compiled]
    base["needs_unchecked"] = pending


def _classify_needs(item: dict, columns: list[str]) -> tuple[list[dict], list[dict], list[dict]]:
    """能变成只读条件的 needs 返回子句。其余保持未核验，不让整条因此失败。"""
    clauses: list[dict] = []
    compiled: list[dict] = []
    pending: list[dict] = []
    known = set(columns)
    needs = item.get("needs") if isinstance(item.get("needs"), list) else []
    for need in needs:
        if not isinstance(need, dict):
            pending.append({"text": "", "source": "", "reason": UNCHECKED})
            continue
        clause = _need_clause(item, need, known)
        if clause is None:
            pending.append(_need_view(need, checked=False))
            continue
        clauses.append(clause)
        compiled.append(need)
    return clauses, compiled, pending


def _need_view(need: dict, *, checked: bool) -> dict:
    text = need.get("text") if isinstance(need.get("text"), str) else ""
    source = need.get("source") if isinstance(need.get("source"), str) else ""
    view = {"text": text, "source": source, "reason": "已核验" if checked else UNCHECKED}
    if checked:
        column = need.get("column")
        op = need.get("op")
        if isinstance(column, str):
            view["column"] = column
        if isinstance(op, str):
            view["op"] = op
    return view


def _need_clause(item: dict, need: dict, known: set[str]) -> dict | None:
    column = need.get("column")
    op = need.get("op")
    if not isinstance(column, str) or IDENT.fullmatch(column) is None or column not in known:
        return None
    if op not in OPS:
        return None
    if op == "is_null" and "value" in need and need.get("value") is not None:
        return None
    clause = {"column": column, "op": op}
    if "value" in need:
        clause["value"] = need.get("value")
    try:
        _clause_sql(item, column, op, clause)
    except ValueError:
        return None
    return clause


def _relation_errors(label: str, item: dict) -> list[str]:
    if "relations" not in item:
        return []
    relations = item.get("relations")
    if not isinstance(relations, list):
        return [f"数据计划「{label}」的 relations 必须是数组"]
    errors = []
    for entry in relations:
        if isinstance(entry, str) and entry.strip():
            continue
        if isinstance(entry, dict) and any(
            isinstance(entry.get(key), str) and entry.get(key).strip()
            for key in ("name", "table", "text")
        ):
            continue
        errors.append(f"数据计划「{label}」的 relations 要写关联名")
    return errors


def _registered_relations(item: dict) -> list[dict]:
    relations = item.get("relations")
    if not isinstance(relations, list):
        return []
    recorded = []
    for entry in relations:
        if isinstance(entry, str) and entry.strip():
            recorded.append({"name": entry.strip(), "status": UNCHECKED})
        elif isinstance(entry, dict):
            name = ""
            for key in ("name", "table", "text"):
                value = entry.get(key)
                if isinstance(value, str) and value.strip():
                    name = value.strip()
                    break
            recorded.append({"name": name, "status": UNCHECKED})
    return recorded


def _cited_sources(item: dict) -> list[str]:
    found: list[str] = []
    for key in ("where", "needs"):
        for entry in item.get(key) or []:
            if not isinstance(entry, dict):
                continue
            source = entry.get("source")
            if isinstance(source, str) and source.strip() and source not in found:
                found.append(source.strip())
    for entry in item.get("relations") or []:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source")
        if isinstance(source, str) and source.strip() and source not in found:
            found.append(source.strip())
    return found


def _identifier_column(item: dict, check: dict | None) -> str:
    for clause in item.get("where") or []:
        if isinstance(clause, dict) and clause.get("op") in {"eq", "in", "range"} and isinstance(clause.get("column"), str):
            return clause["column"]
    if isinstance(check, dict):
        for column in check.get("pk") or []:
            if isinstance(column, str) and column:
                return column
    return ""


def _clause_sql(item: dict, column: str, op: str, clause: dict) -> str:
    value = clause.get("value") if isinstance(clause, dict) else None
    quoted = f"`{column}`"
    if isinstance(clause, dict) and _harvests(item) and _harvest_clause(op, value, clause):
        return f"{quoted} IS NOT NULL AND {quoted} <> ''"
    if op == "eq":
        return f"{quoted} = {_literal(item, value)}"
    if op == "ne":
        return f"{quoted} <> {_literal(item, value)}"
    if op == "in":
        if not isinstance(value, list) or not value:
            raise ValueError(f"数据计划「{_id(item)}」的条件 {column} 要有字符串值")
        joined = ", ".join(_literal(item, item_value) for item_value in value)
        return f"{quoted} IN ({joined})"
    if op == "is_null":
        return f"{quoted} IS NULL"
    if op == "range":
        if not isinstance(value, dict):
            raise ValueError(f"数据计划「{_id(item)}」的条件 {column} 要写起止")
        parts = []
        start = value.get("start")
        end = value.get("end")
        if isinstance(start, str) and start:
            parts.append(f"{quoted} >= {_literal(item, start)}")
        if isinstance(end, str) and end:
            parts.append(f"{quoted} < {_literal(item, end)}")
        if not parts:
            raise ValueError(f"数据计划「{_id(item)}」的条件 {column} 要写起止")
        return " AND ".join(parts)
    raise ValueError(f"数据计划「{_id(item)}」的运算符只能是 eq、ne、in、is_null、range")


def _literal(item: dict, value) -> str:
    if not isinstance(value, str) or any(char in value for char in _UNSAFE):
        raise ValueError(f"数据计划「{_id(item)}」的条件值不能包含反斜杠或换行")
    return "'" + value.replace("'", "''") + "'"


def _where_text(item: dict) -> str:
    parts = []
    harvest = _harvests(item)
    for clause in item.get("where") or []:
        if not isinstance(clause, dict):
            continue
        column = str(clause.get("column") or "")
        op = clause.get("op")
        value = clause.get("value")
        if harvest and _harvest_clause(op, value, clause):
            parts.append(f"{column} 有值")
        elif op == "eq":
            parts.append(f"{column} = 「{value}」")
        elif op == "ne":
            parts.append(f"{column} <> 「{value}」")
        elif op == "in" and isinstance(value, list):
            parts.append(f"{column} 属于 「{'、'.join(str(item_value) for item_value in value)}」")
        elif op == "is_null":
            parts.append(f"{column} 为空")
        elif op == "range" and isinstance(value, dict):
            parts.append(f"{column} 从 「{value.get('start') or ''}」到 「{value.get('end') or ''}」")
    return "、".join(parts) or "没有条件"


def _database(item: dict, check: dict | None, allowed: list[str]) -> str:
    for source in (item, check or {}):
        if not isinstance(source, dict):
            continue
        name = source.get("database")
        if isinstance(name, str) and name:
            if name not in allowed or IDENT.fullmatch(name) is None:
                return ""
            return name
    if len(allowed) == 1 and isinstance(allowed[0], str) and IDENT.fullmatch(allowed[0]):
        return allowed[0]
    return ""


def _live_table(live, planned: str) -> tuple[str, list[str]]:
    if isinstance(live, dict):
        table = live.get("table") if isinstance(live.get("table"), str) and live.get("table") else planned
        columns = live.get("columns")
        if isinstance(columns, list):
            return table, [column for column in columns if isinstance(column, str) and column]
        return table, []
    if isinstance(live, list):
        return planned, [column for column in live if isinstance(column, str) and column]
    return planned, []


def _row_values(rows: list, item: dict, check: dict | None) -> list[str]:
    """只留下用例要填的标识，不把整行写进基线。"""
    column = _identifier_column(item, check)
    values: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or not column:
            continue
        raw = row.get(column)
        if raw is None:
            continue
        text = str(raw).strip()
        if text and text not in values:
            values.append(text)
        if len(values) == ROW_LIMIT:
            break
    return values


def _remember_values(test_values: dict, item: dict, values: list) -> None:
    item_id = item.get("id")
    if isinstance(item_id, str) and item_id:
        test_values[item_id] = list(values)
    check_id = item.get("check_id")
    if isinstance(check_id, str) and check_id:
        test_values[check_id] = list(values)


def _read_baseline(run_dir: Path) -> dict | None:
    path = run_dir / "baseline.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _split_cases(plan: dict, document: dict) -> tuple[list[str], list[tuple[str, str]]]:
    items = document.get("items") if isinstance(document.get("items"), dict) else {}
    ready = []
    blocked = []
    for case in plan.get("cases") or []:
        if not isinstance(case, dict) or not case.get("id"):
            continue
        case_id = str(case["id"])
        item = items.get(case.get("data_plan_id"))
        if isinstance(item, dict) and item.get("status") == "ready" and _has_steps(case):
            ready.append(case_id)
            continue
        reason = item.get("reason") if isinstance(item, dict) else ""
        if isinstance(item, dict) and item.get("status") == "ready":
            reason = f"用例「{case_id}」没有可执行步骤"
        if not isinstance(reason, str) or not reason.strip():
            reason = "没有这条数据计划"
        blocked.append((case_id, reason.strip()))
    return ready, blocked


def _write_blocked(run_dir: Path, blocked: list[tuple[str, str]]) -> None:
    plan = {}
    from qa_platform.runner.baseline import _load_plan

    loaded = _load_plan(run_dir)
    if isinstance(loaded, dict):
        plan = loaded
    cases = {
        str(case.get("id")): case
        for case in (plan.get("cases") or [])
        if isinstance(case, dict) and case.get("id")
    }
    for case_id, reason in blocked:
        folder = run_dir / "cases" / case_id
        path = folder / "case.json"
        existing = {}
        if path.is_file() and not path.is_symlink():
            try:
                loaded_case = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                loaded_case = None
            if isinstance(loaded_case, dict):
                existing = loaded_case
        if existing.get("status") == "passed":
            continue
        case = cases.get(case_id) or {}
        steps = [step for step in (case.get("steps") or []) if isinstance(step, dict)]
        write_json(path, {
            "id": case_id,
            "case_id": case_id,
            "title": case.get("title") or existing.get("title") or "",
            "goal": case.get("goal") or existing.get("goal") or "",
            "start": case.get("start") if isinstance(case.get("start"), str) else existing.get("start") or "",
            "expect_text": case.get("expect_text") if case.get("expect_text") is not None else existing.get("expect_text"),
            "check_id": case.get("check_id"),
            "acceptance_id": case.get("acceptance_id") or "",
            "data_plan_id": case.get("data_plan_id") or "",
            "status": "blocked",
            "pending": None,
            "steps": steps,
            "rounds": existing.get("rounds") or [],
            "seen": existing.get("seen") or "",
            "observed": False,
            "blocked_reason": reason,
            "filled_values": [],
            "result_reason": reason,
            "observation": None,
            "sealed": False,
        })
