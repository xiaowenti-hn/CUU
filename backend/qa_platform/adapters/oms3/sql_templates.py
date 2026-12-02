"""OMS3 造数里允许程序渲染的 SQL。这里没有现成语句，只有表和列。"""

START_ROW = {
    "name": "start_row",
    "op": "insert",
    "table": "qa_platform_start",
    "columns": [
        {"name": "run_key", "param": "run_key"},
        {"name": "ready", "literal": 1},
    ],
    "expected_rows": 1,
    "rollback": "isolate",
    "purpose": "起始状态",
    "compensation": "没有安全的删除。写过之后若后续失败，保留并隔离",
}
