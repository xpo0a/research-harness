"""Default policy for brand-new installations. Treat unknown topics as blocked."""
SUPPORTED = frozenset({"replication", "diagnosis", "external", "sensitivity"})


def hold(plan):
    if plan.get("body", {}).get("topic") not in SUPPORTED:
        return "研究类型未登记。请先由项目负责人补充适用规则。"
    return ""


def refine(plan, context, hypotheses, design):
    return hypotheses, design
