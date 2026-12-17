"""读取版本化语义快照；所有依赖均须能追溯到模型关系。"""

import hashlib
import json
from pathlib import Path

from .errors import DataBuilderError
from .semacore import read_space_graph

CATALOG_ROOT = Path(__file__).parent / "catalog"


class SemanticCatalog:
    def __init__(self, root: Path = CATALOG_ROOT, *, graph: dict | None = None):
        self.template = json.loads((root / "basic_order.json").read_text(encoding="utf-8"))
        if graph is None:
            raw = (root / "semantic.json").read_bytes()
            self.model = json.loads(raw)
        else:
            self.model = self._remote_model(graph)
            raw = json.dumps(self.model, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        self.digest = hashlib.sha256(raw).hexdigest()
        if graph is not None:
            self.model["version"] = f"semacore:{graph['spaceId']}:{self.digest[:12]}"
        self.nodes = {n["key"]: n for n in self.model["nodes"]}
        self.relations = {(e["fromKey"], e["toKey"]): e for e in self.model["relations"]}
        if len(self.nodes) != len(self.model["nodes"]):
            raise DataBuilderError("语义模型包含重复本体")
        if any(a not in self.nodes or b not in self.nodes for a, b in self.relations):
            raise DataBuilderError("语义模型包含悬空关系")

    @classmethod
    def remote(cls):
        return cls(graph=read_space_graph())

    @staticmethod
    def _remote_model(graph: dict) -> dict:
        try:
            nodes = [{
                "key": node["key"], "name": node["name"], "nodeType": node["nodeType"],
                "definition": node.get("definition"), "properties": node["properties"],
                "candidate_table": node.get("tableName"),
            } for node in graph["nodes"]]
            edges = [{key: edge.get(key) for key in (
                "fromKey", "toKey", "relType", "relLabel", "condition", "description",
            )} for edge in graph["edges"]]
            return {"space_id": graph["spaceId"], "space_name": graph["spaceName"],
                    "nodes": sorted(nodes, key=lambda node: node["key"]),
                    "relations": sorted(edges, key=lambda edge: (edge["fromKey"], edge["toKey"], edge["relType"]))}
        except (KeyError, TypeError, AttributeError) as exc:
            raise DataBuilderError("SemaCore 返回的模型结构无效", status_code=502) from exc

    def get(self, template_id: str) -> dict:
        if template_id != self.template["id"]:
            raise DataBuilderError("找不到基础数据模板", status_code=404)
        return self.template

    def expand(self, template_id: str) -> tuple[list[str], list[dict]]:
        template = self.get(template_id)
        objects = template["objects"]
        order, visiting, done, evidence = [], set(), set(), []

        def visit(alias):
            if alias in visiting:
                raise DataBuilderError("模板准备依赖存在循环")
            if alias in done:
                return
            if alias not in objects or objects[alias]["ontology"] not in self.nodes:
                raise DataBuilderError("模板引用了不存在的对象")
            visiting.add(alias)
            obj = objects[alias]
            node = self.nodes[obj["ontology"]]
            if node.get("candidate_table") != obj["table"]:
                raise DataBuilderError(f"{alias} 与语义表绑定不一致")
            for dependency in obj["requires"]:
                path = obj.get("dependency_paths", {}).get(dependency)
                if not path:
                    raise DataBuilderError(f"{alias} 缺少依赖的语义依据")
                edges = []
                for pair in path:
                    relation = self.relations.get(tuple(pair))
                    if relation is None:
                        raise DataBuilderError(f"{alias} 的语义依赖路径缺失")
                    edges.append({k: relation[k] for k in (
                        "fromKey", "toKey", "relType", "relLabel", "evidence", "status", "condition", "description",
                    ) if k in relation})
                evidence.append({"object": alias, "requires": dependency, "relations": edges})
                visit(dependency)
            visiting.remove(alias)
            done.add(alias)
            order.append(alias)

        for root in template["roots"]:
            visit(root)
        return order, evidence
