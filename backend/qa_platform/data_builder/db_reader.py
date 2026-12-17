"""唯一的数据库入口：固定 SIT 范围、程序构造的 SELECT、只读事务。"""

import csv
import io
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from qa_platform.runner.sql_grammar import GrammarError, assert_read_only, tokenize

from .errors import DataBuilderError
from .models import Column, SIT_DATABASE, TableSchema
from .sql_values import identifier, literal

FUNCTIONS = {"DATABASE", "VERSION", "COALESCE", "MAX", "COUNT", "GROUP_CONCAT", "CONVERT", "CAST"}
GROUP_WORDS = {"IN", "FROM", "AS", "WHERE", "AND", "OR", "SELECT", "EXISTS", "WHEN"}
METADATA = {"COLUMNS", "STATISTICS", "TABLES"}
SIT_MALL_APP_TABLE = ("oms3_sit_admin", "admin_mall_app")


def parse_tsv(text: str) -> list[dict]:
    # MySQL batch 模式用反斜杠表示字段中的控制字符；csv 默认引号规则不适用于 TSV。
    rows = list(csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE))
    if not rows:
        raise DataBuilderError("数据库未返回查询表头", status_code=502)
    header, *body = rows
    if len(set(header)) != len(header) or any(not s for s in header):
        raise DataBuilderError("数据库查询表头无效", status_code=502)
    escapes = {"0": "\x00", "b": "\b", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a", "\\": "\\"}

    def decode(value):
        if value in {"NULL", r"\N"}:
            return None
        return re.sub(r"\\([0bnrtZ\\])", lambda m: escapes[m[1]], value)

    result = []
    for row in body:
        if len(row) != len(header):
            raise DataBuilderError("数据库查询结果列数异常", status_code=502)
        result.append(dict(zip(header, map(decode, row))))
    return result


class SitReader:
    def __init__(self, database: str = SIT_DATABASE, *, tables=(), script: Path | None = None, executor=None):
        if database != SIT_DATABASE:
            raise DataBuilderError("当前数据生成仅支持 oms3_sit_biz")
        self.database = database
        self.tables = frozenset(tables)
        for table in self.tables:
            identifier(table)
        self.script = script or Path.home() / ".codex/skills/query-db/scripts/query.sh"
        self.executor = executor
        self.evidence: list[dict] = []

    def qualified(self, table: str) -> str:
        if table not in self.tables:
            raise DataBuilderError("查询表不在当前模板范围内")
        return identifier(self.database) + "." + identifier(table)

    def _select(self, sql: str, *, mall_app_lookup: bool = False) -> list[dict]:
        try:
            assert_read_only(sql)
        except GrammarError as exc:
            raise DataBuilderError("只允许程序构造的只读查询") from exc
        tokens = tokenize(sql)
        if not tokens or tokens[0] != "SELECT" or any(s in sql for s in ("/*", "--", "#")) or "@" in sql.replace("@@", ""):
            raise DataBuilderError("查询语句不在只读范围内")
        if "FOR" in tokens:
            raise DataBuilderError("不允许锁定读取")
        for i, token in enumerate(tokens[:-1]):
            if tokens[i + 1] == "(" and token not in FUNCTIONS | GROUP_WORDS and re.fullmatch(r"[A-Z_]+", token):
                raise DataBuilderError("查询包含未允许的函数")
        # 除限定的元数据表外，每一个实际表都必须显式限定为当前 SIT 库。
        refs = re.findall(r"\b(?:FROM|JOIN)\s+([`A-Za-z_][`A-Za-z0-9_.]*)", sql, re.I)
        for ref in refs:
            parts = ref.replace("`", "").split(".")
            allowed = len(parts) == 2 and (
                (parts[0] == self.database and parts[1] in self.tables)
                or (parts[0].lower() == "information_schema" and parts[1].upper() in METADATA)
                or (mall_app_lookup and tuple(parts) == SIT_MALL_APP_TABLE)
            )
            if not allowed:
                raise DataBuilderError("查询超出当前 SIT 表范围")
        if self.executor is None and not self.script.is_file():
            raise DataBuilderError("未找到 query-db 查询脚本", status_code=503)
        wrapped = "START TRANSACTION READ ONLY; SET SESSION MAX_EXECUTION_TIME=15000; " + sql.rstrip(";") + "; ROLLBACK;"
        argv = [str(self.script), self.database, "-e", wrapped]
        try:
            result = self.executor(argv) if self.executor else subprocess.run(
                argv, capture_output=True, text=True, timeout=90, check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise DataBuilderError("SIT 只读查询超时或连接不可用", status_code=503) from exc
        if result.returncode != 0:
            # 不把脚本的凭据处理或底层连接信息带入 API 和日志。
            raise DataBuilderError("SIT 只读查询失败，请检查已保存的 query-db 连接", status_code=503)
        rows = parse_tsv(result.stdout)
        self.evidence.append({
            "sql": sql, "row_count": len(rows), "transaction": "READ ONLY",
            "queried_at": datetime.now(timezone.utc).isoformat(),
        })
        return rows

    def environment(self) -> dict:
        row = self._select(
            "SELECT DATABASE() AS database_name, VERSION() AS mysql_version, "
            "@@session.sql_mode AS sql_mode, @@session.time_zone AS time_zone"
        )[0]
        if row["database_name"] != self.database:
            raise DataBuilderError("查询连接的数据库与目标不一致", status_code=503)
        return row

    def schema(self) -> dict[str, TableSchema]:
        names = ",".join(literal(t) for t in sorted(self.tables))
        where = f"TABLE_SCHEMA={literal(self.database)} AND TABLE_NAME IN ({names})"
        tables = self._select(f"SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE {where}")
        columns = self._select(
            "SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,COLUMN_KEY,EXTRA "
            f"FROM information_schema.COLUMNS WHERE {where} ORDER BY TABLE_NAME,ORDINAL_POSITION"
        )
        indexes = self._select(
            "SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,"
            "GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX SEPARATOR ',') AS indexed_columns "
            f"FROM information_schema.STATISTICS WHERE {where} "
            "GROUP BY TABLE_NAME,INDEX_NAME,NON_UNIQUE ORDER BY TABLE_NAME,INDEX_NAME"
        )
        result = {}
        for table in tables:
            name = table["TABLE_NAME"]
            result[name] = TableSchema(
                table=name, engine=table["ENGINE"] or "",
                columns={r["COLUMN_NAME"]: Column(
                    name=r["COLUMN_NAME"], sql_type=r["COLUMN_TYPE"], nullable=r["IS_NULLABLE"] == "YES",
                    default=r["COLUMN_DEFAULT"], key=r["COLUMN_KEY"] or "", extra=r["EXTRA"] or "",
                ) for r in columns if r["TABLE_NAME"] == name},
                indexes=[r for r in indexes if r["TABLE_NAME"] == name],
            )
        if set(result) != self.tables:
            raise DataBuilderError("目标库缺少模板所需表", details=sorted(self.tables - set(result)))
        if any(t.engine != "InnoDB" for t in result.values()):
            raise DataBuilderError("当前模板需要 InnoDB 事务表")
        return result

    def maximums(self, schemas: dict[str, TableSchema], tables: list[str]) -> dict[str, int]:
        parts = [
            f"SELECT {literal(t)} AS table_name, COALESCE(MAX({identifier(schemas[t].primary_key)}),0) AS max_id FROM {self.qualified(t)}"
            for t in tables
        ]
        return {r["table_name"]: int(r["max_id"]) for r in self._select(" UNION ALL ".join(parts))}

    def sample(self, table: str, fields: list[str], filters: dict, schema: TableSchema) -> dict:
        requested = list(dict.fromkeys(fields + list(filters) + [schema.primary_key]))
        if not set(requested) <= set(schema.columns):
            raise DataBuilderError(f"{table} 缺少初始值查询字段")
        selected = ",".join(identifier(f) for f in requested)
        conditions = " AND ".join(f"{identifier(f)}={literal(v)}" for f, v in filters.items()) or "1=1"
        sql = (
            f"SELECT {','.join(identifier(f) for f in fields)} FROM "
            f"(SELECT {selected} FROM {self.qualified(table)} ORDER BY {identifier(schema.primary_key)} DESC LIMIT 2000) sample "
            f"WHERE {conditions} ORDER BY {identifier(schema.primary_key)} DESC LIMIT 1"
        )
        rows = self._select(sql)
        return rows[0] if rows else {}

    def express(self, express_id: str | None = None) -> dict:
        where = "is_enable=1" + (f" AND express_id={int(express_id)}" if express_id is not None else "")
        rows = self._select(
            f"SELECT express_id,express_code,express_name FROM {self.qualified('oms_express')} "
            f"WHERE {where} ORDER BY express_id DESC LIMIT 1"
        )
        if not rows:
            raise DataBuilderError("未找到可复用的启用快递")
        return rows[0]

    def store_mall_app(self, mall_type: int, mall_app_id: int | None) -> dict:
        table = ".".join(map(identifier, SIT_MALL_APP_TABLE))
        where = f"mall_type={literal(mall_type)} AND is_enable=1"
        if mall_app_id is not None:
            where += f" AND mall_app_id={literal(mall_app_id)}"
        rows = self._select(
            f"SELECT mall_app_id,mall_app_name,mall_type FROM {table} WHERE {where} ORDER BY mall_app_id LIMIT 2",
            mall_app_lookup=True,
        )
        if not rows:
            raise DataBuilderError(f"SIT 管理库找不到平台类型 {mall_type} 对应的启用商城应用")
        if len(rows) > 1:
            raise DataBuilderError(f"SIT 平台类型 {mall_type} 有多个启用商城应用，请提供 store.mall_app_id")
        return rows[0]

    def conflicts(self, rows_by_table: dict[str, list[dict]], schemas: dict[str, TableSchema], code_fields: dict) -> list[dict]:
        parts = []
        for table, rows in rows_by_table.items():
            pk = schemas[table].primary_key
            terms = [f"{identifier(pk)} IN ({','.join(literal(r[pk]) for r in rows)})"]
            code = code_fields.get(table)
            if code:
                terms.append(f"{identifier(code)} IN ({','.join(literal(r[code]) for r in rows)})")
            parts.append(f"SELECT {literal(table)} AS table_name, COUNT(*) AS conflict_count FROM {self.qualified(table)} WHERE " + " OR ".join(terms))
        found = self._select(" UNION ALL ".join(parts))
        if any(int(r["conflict_count"]) for r in found):
            raise DataBuilderError("本批 ID 或业务编码已存在", status_code=409, details=found)
        return found

    def verify_rows(self, table: str, primary_key: str, rows: list[dict]) -> tuple[int, int]:
        """只统计本批主键中存在和匹配的记录，不返回业务字段值。"""
        found = matched = 0
        ids, predicates = [], []
        size = 0

        def check():
            key = identifier(primary_key)
            sql = (
                "SELECT COUNT(*) AS found_rows, "
                f"COUNT(CASE WHEN {' OR '.join(predicates)} THEN 1 END) AS matched_rows "
                f"FROM {self.qualified(table)} WHERE {key} IN ({','.join(ids)})"
            )
            result, = self._select(sql)
            return int(result["found_rows"]), int(result["matched_rows"])

        for row in rows:
            # 用 UTF-8 字节比对文本，避免客户端与业务字段的排序规则冲突。
            terms = []
            for field, value in row.items():
                column = identifier(field)
                encoded = literal(value)
                if isinstance(value, str):
                    column = f"CAST(CONVERT({column} USING utf8mb4) AS BINARY)"
                    encoded = f"X'{value.encode('utf-8').hex()}'"
                terms.append(f"{column} <=> {encoded}")
            predicate = "(" + " AND ".join(terms) + ")"
            if ids and size + len(predicate) > 32000:
                present, equal = check()
                found += present
                matched += equal
                ids, predicates, size = [], [], 0
            ids.append(literal(row[primary_key]))
            predicates.append(predicate)
            size += len(predicate)
        if ids:
            present, equal = check()
            found += present
            matched += equal
        return found, matched
