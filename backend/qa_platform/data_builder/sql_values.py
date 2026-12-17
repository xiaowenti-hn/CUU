import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from .errors import DataBuilderError
from .models import Column

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def identifier(value: str) -> str:
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise DataBuilderError("无效的表名或字段名")
    return "`" + value + "`"


@dataclass(frozen=True)
class CurrentTimestamp:
    pass


NOW = CurrentTimestamp()


def literal(value) -> str:
    if isinstance(value, CurrentTimestamp):
        return "CURRENT_TIMESTAMP"
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, Decimal)):
        if isinstance(value, Decimal) and not value.is_finite():
            raise DataBuilderError("金额必须是有限数值")
        return str(value) if isinstance(value, int) else format(value, "f")
    if not isinstance(value, str):
        raise DataBuilderError("不支持的 SQL 值类型")
    # 特殊字符用十六进制字面量，避免依赖执行客户端的反斜杠转义模式。
    if any(c in value for c in "'\\\x00\n\r\t\x1a"):
        return "CONVERT(X'" + value.encode("utf-8").hex() + "' USING utf8mb4)"
    return "'" + value + "'"


def checked_value(column: Column, value):
    if value is None:
        if not column.nullable:
            raise DataBuilderError(f"必填字段 {column.name} 不能为 NULL")
        return None
    typ = column.sql_type.lower()
    if isinstance(value, CurrentTimestamp):
        if not any(t in typ for t in ("datetime", "timestamp")):
            raise DataBuilderError(f"{column.name} 不是时间字段")
        return value
    if "int" in typ or typ.startswith("bit"):
        text = str(int(value)) if isinstance(value, bool) else str(value)
        if not re.fullmatch(r"-?[0-9]+", text):
            raise DataBuilderError(f"{column.name} 必须为整数")
        number = int(text)
        bits = 64 if "bigint" in typ else 24 if "mediumint" in typ else 16 if "smallint" in typ else 8 if "tinyint" in typ else 32
        if typ.startswith("bit"):
            bits = int(re.search(r"\((\d+)\)", typ).group(1))
        unsigned = "unsigned" in typ or typ.startswith("bit")
        low, high = (0, 2**bits - 1) if unsigned else (-2 ** (bits - 1), 2 ** (bits - 1) - 1)
        if not low <= number <= high or (typ == "tinyint(1)" and number not in (0, 1)):
            raise DataBuilderError(f"{column.name} 超出字段取值范围")
        return number
    if any(t in typ for t in ("decimal", "double", "float")):
        try:
            number = Decimal(str(value))
        except InvalidOperation as exc:
            raise DataBuilderError(f"{column.name} 必须为数值") from exc
        if not number.is_finite():
            raise DataBuilderError(f"{column.name} 必须为有限数值")
        if "unsigned" in typ and number < 0:
            raise DataBuilderError(f"{column.name} 不能为负数")
        size = re.search(r"\((\d+),(\d+)\)", typ)
        if size:
            precision, scale = map(int, size.groups())
            try:
                outside = abs(number) >= Decimal(10) ** (precision - scale) or number != number.quantize(Decimal(1).scaleb(-scale))
            except InvalidOperation as exc:
                raise DataBuilderError(f"{column.name} 超出字段精度") from exc
            if outside:
                raise DataBuilderError(f"{column.name} 超出字段精度")
        return number
    if not isinstance(value, str):
        raise DataBuilderError(f"{column.name} 必须为文本")
    if typ.startswith(("datetime", "timestamp", "date", "time")):
        try:
            if typ.startswith(("datetime", "timestamp")):
                parsed = datetime.fromisoformat(value)
                if parsed.tzinfo is not None:
                    raise ValueError("需要数据库本地时间")
                value = parsed.isoformat(sep=" ")
            elif typ.startswith("date"):
                value = date.fromisoformat(value).isoformat()
            else:
                parsed_time = time.fromisoformat(value)
                if parsed_time.tzinfo is not None:
                    raise ValueError("需要数据库本地时间")
                value = parsed_time.isoformat()
        except ValueError as exc:
            raise DataBuilderError(f"{column.name} 不是合法的数据库日期时间") from exc
    size = re.match(r"(?:var)?char\((\d+)\)", typ)
    if size and len(value) > int(size.group(1)):
        raise DataBuilderError(f"{column.name} 超出字段长度 {size.group(1)}")
    byte_limit = 255 if typ == "tinytext" else 65535 if typ == "text" else 16777215 if typ == "mediumtext" else None
    if byte_limit is not None and len(value.encode("utf-8")) > byte_limit:
        raise DataBuilderError(f"{column.name} 超出字段字节长度")
    return value
