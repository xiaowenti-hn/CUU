"""向自动化用例提供已核验批次的资源引用。"""

from .errors import DataBuilderError
from .store import GenerationStore


def automation_fixtures(store: GenerationStore, generation_id: str) -> dict:
    state = store.read(generation_id)
    verification_status = state.get("verification_status")
    if state["status"] != "generated" or verification_status != "matched":
        raise DataBuilderError("批次须通过 SIT 只读核验后才能用于自动化",
                               status_code=409, details={"verification_status": verification_status})

    snapshot = store.read_json(generation_id, "snapshot.json")
    manifest = store.read_json(generation_id, "manifest.json")
    resources = {resource["alias"]: resource for resource in manifest["resources"]}
    aliases = {(resource["object"], resource["id"]): alias for alias, resource in resources.items()}

    orders = {
        aliases["order", row["sales_order_id"]]: {
            "store": aliases["store", row["store_id"]],
            "amount": row["actual_amount"],
            "items": [],
        }
        for row in snapshot["rows"]["oms_sales_order"]
    }
    for row in snapshot["rows"]["oms_sales_order_detail"]:
        orders[aliases["order", row["sales_order_id"]]]["items"].append({
            "sku": aliases["sku", row["sku_id"]],
            "quantity": row["quantity"],
            "unit_price": row["selling_amount"],
        })

    return {
        "format_version": 1,
        "generation_id": generation_id,
        "batch_key": state["batch_key"],
        "database": state["database"],
        "verified_at": state["verification"]["verified_at"],
        "resources": resources,
        "orders": orders,
    }
