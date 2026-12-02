"""OMS3 适配器。未批准的写操作只停留在预览；整份造数计划批准后才按计划发出。"""

from qa_platform.adapters.oms3.adapter import approve, execute, inspect, list_capabilities, preview
from qa_platform.adapters.oms3.catalog import ADAPTER_VERSION, CAPABILITIES

__all__ = [
    "ADAPTER_VERSION",
    "CAPABILITIES",
    "approve",
    "execute",
    "inspect",
    "list_capabilities",
    "preview",
]
