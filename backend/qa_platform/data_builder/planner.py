from .errors import DataBuilderError
from .models import GenerateRequest
from .semantic import SemanticCatalog


def plan(request: GenerateRequest, catalog: SemanticCatalog) -> dict:
    template = catalog.get(request.template_id)
    order, dependencies = catalog.expand(request.template_id)
    if set(request.initial_values) - set(order):
        raise DataBuilderError("initial_values 包含模板之外的对象")
    objects = []
    for alias in order:
        spec = template["objects"][alias]
        count = 1 if spec["count"] == "one" else getattr(request, spec["count"])
        objects.append({**spec, "alias": alias, "count": count})
    return {
        "template_id": template["id"], "template_version": template["version"],
        "database": request.database, "goal": template["goal"],
        "semantic_version": catalog.model["version"], "semantic_sha256": catalog.digest,
        "semantic_space_id": catalog.model.get("space_id"),
        "objects": objects, "dependencies": dependencies, "rules": template["rules"],
        "scope": {"stock": "balance_only", "order": "new", "write_execution": "user_only"},
    }
