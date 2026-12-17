import argparse
import json
from pathlib import Path

from pydantic import ValidationError

from .errors import DataBuilderError
from .models import DEFAULT_PREFIX, GenerateRequest
from .semantic import SemanticCatalog
from .service import generate, regenerate
from .snapshot import MAX_IMPORT_BYTES

DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parents[3] / "var/data-generations"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SIT 只读采集与基础 SQL 生成；不执行写入")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("templates", help="列出本地注册的语义模板")
    command = sub.add_parser("generate", help="只读查询 SIT 并导出 SQL")
    command.add_argument("--request", type=Path, help="集中参数 JSON 文件")
    command.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    command.add_argument("--sku-count", type=int, default=3)
    command.add_argument("--order-count", type=int, default=5)
    command.add_argument("--quantity", type=int, default=1)
    command.add_argument("--stock", type=int, default=100)
    command.add_argument("--price", default="10.00")
    command.add_argument("--prefix", default=DEFAULT_PREFIX)
    reuse = sub.add_parser("reuse", help="由上一批 SQL 重新生成测试数据")
    reuse.add_argument("--sql", required=True, type=Path, help="上一批生成的 SQL 文件")
    reuse.add_argument("--overrides", type=Path, help="需要修改的参数 JSON 文件")
    reuse.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    args = parser.parse_args(argv)
    try:
        if args.command == "templates":
            catalog = SemanticCatalog.remote()
            template = catalog.template
            print(json.dumps({"id": template["id"], "name": template["name"],
                              "semantic_space_id": catalog.model["space_id"], "semantic_version": catalog.model["version"],
                              "defaults": GenerateRequest().model_dump(mode="json")}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "reuse":
            with args.sql.open("rb") as file:
                raw = file.read(MAX_IMPORT_BYTES + 1)
            overrides = json.loads(args.overrides.read_text(encoding="utf-8")) if args.overrides else {}
            state = regenerate(raw, overrides, args.output_root)
        else:
            if args.request:
                request = GenerateRequest.model_validate_json(args.request.read_text(encoding="utf-8"))
            else:
                request = GenerateRequest(sku_count=args.sku_count, order_count=args.order_count, line_quantity=args.quantity,
                                          stock_quantity=args.stock, selling_price=args.price, prefix=args.prefix)
            state = generate(request, args.output_root)
        print(json.dumps({**state, "output_directory": str(args.output_root / state["id"])}, ensure_ascii=False, indent=2))
        return 0
    except (DataBuilderError, ValidationError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
