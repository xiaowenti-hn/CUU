"""外部系统适配器。业务系统的接口映射放在各自的包里。"""


def build_prep(adapter: str, **kwargs) -> dict:
    if adapter != "oms3":
        from qa_platform.runner.prep import PrepError

        raise PrepError("没有这个适配器")
    from qa_platform.adapters.oms3.prepare import INTENT, build_partial_refund

    if kwargs.get("intent") != INTENT:
        from qa_platform.runner.prep import PrepError

        raise PrepError("还没有这条造数链路")
    return build_partial_refund(**{key: value for key, value in kwargs.items() if key != "intent"})


def perform_prep(run_dir, plan, **kwargs) -> dict:
    if not isinstance(plan, dict) or plan.get("adapter") != "oms3-trade-1":
        return {
            "status": "blocked",
            "reason": "没有这个适配器",
            "verified": False,
            "produced": [],
            "evidence": [],
        }
    from qa_platform.adapters.oms3.prepare import perform

    return perform(run_dir, plan, **kwargs)
