"""Read-only scientific preflight. REVIEW always requires a human decision.

The plan's content hash checks internal consistency, not its origin. The caller
must load the authoritative plan from Harness and separately check execution
authorization. Neither this module nor any text in the context grants it.
"""
import hashlib
import json
import math
import re
import unicodedata


_FIELDS = "topic source title why question cohort endpoint check stop budget".split()
_RESERVED = {
    "approve", "approved", "decision", "reviewed", "state", "verdict",
    "authorization", "authorized", "execute", "command", "program", "submit",
}


def _norm(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _revision(body):
    try:
        encoded = json.dumps(body, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        return None
    return hashlib.sha256(encoded).hexdigest()


def _check_plan(plan, body, errors, checks):
    revision = _revision(body)
    if not revision or plan.get("revision") != revision or plan.get("id") != "P-" + revision[:10]:
        errors.append("正文摘要、完整版本或计划编号不一致，请重新读取原计划。")
    else:
        checks.append("计划正文与完整版本、编号一致。")
    missing = [k for k in _FIELDS if not _norm(body.get(k))]
    if missing:
        errors.append("计划缺少有效字段 " + "、".join(missing) + "。")
    state = plan.get("state")
    if state not in ("PENDING", "APPROVED", "RETURNED"):
        errors.append("未知的计划状态。")
    elif state in ("APPROVED", "RETURNED"):
        reviewed = plan.get("reviewed")
        if type(reviewed) not in (int, float) or not 0 < reviewed < math.inf:
            errors.append("标记为已评审的计划缺少有效评审时间，请核对原始记录。")
    checks.append("审批由 Harness 按版本核对。备注、反馈和本次审查均不授予执行权限。")


def _check_design(hypotheses, design, errors, checks):
    seen_ids, claims = set(), set()
    if not isinstance(hypotheses, list):
        hypotheses = []
    for item in hypotheses:
        if not isinstance(item, dict):
            errors.append("假设条目必须是结构化对象。")
            continue
        hid, claim, rival, test = (_norm(item.get(k)) for k in ("id", "claim", "rival", "falsifier"))
        if not all((hid, claim, rival, test)) or len({claim, rival, test}) < 3:
            errors.append("每项假设须注明编号、主张、不同的竞争解释和可证伪条件。")
        if hid in seen_ids or claim in claims:
            errors.append("假设编号或主张重复。")
        seen_ids.add(hid)
        claims.add(claim)
    if len(claims) < 2:
        errors.append("至少提出两项不同的解释供比较。")
    for key, label in (("question", "研究问题"), ("endpoint", "终点"),
                       ("stop", "停止条件"), ("budget", "预算")):
        if not _norm(design.get(key)):
            errors.append("实验设计缺少" + label + "。")
    for key, size, msg in (("arms", 2, "至少需要两个不同的比较组。"),
                           ("controls", 1, "请明确控制条件。")):
        values = design.get(key)
        if not isinstance(values, list) or not all(map(_norm, values)) or len(set(map(_norm, values))) < size:
            errors.append(msg)
    if any(_RESERVED.intersection(map(_norm, obj)) for obj in [design, *hypotheses]
           if isinstance(obj, dict)):
        errors.append("科研角色输出中包含审批或执行字段，请重新生成。")
    if not errors:
        checks.append("已检查竞争假设、比较组、控制条件、终点、停止条件和预算的结构。")


def audit(plan, context, hypotheses, design):
    """Return a deterministic advisory report without modifying any input."""
    plan = plan if isinstance(plan, dict) else {}
    context = context if isinstance(context, dict) else {}
    design = design if isinstance(design, dict) else {}
    body = plan.get("body") if isinstance(plan.get("body"), dict) else {}
    errors, checks, questions = [], [], []
    _check_plan(plan, body, errors, checks)
    if _RESERVED.intersection(map(_norm, body)):
        errors.append("计划正文含有审批或执行字段，不能作为评审凭据。")
    _check_design(hypotheses, design, errors, checks)

    topic = body.get("topic")
    if topic == "external":
        questions.extend(["独立采集批次是否与调参数据隔离？", "是否已冻结评价指标和样本量？"])
    elif topic == "sensitivity":
        questions.extend(["分组是否预先固定？", "如何报告不利结果和缺失样本？"])
    elif topic == "diagnosis":
        questions.append("能否凭冻结输入、首个失败分片和退出记录区分执行故障与假设失败？")
    else:
        questions.append("是否具备原始运行凭据、任务全集、配对分母、冻结协议和独立复算容差？")
    questions.append("哪些数据已用于选择方法或调参？如何处理多重比较、缺失和重复记录？")
    if context.get("notes") or context.get("feedback"):
        questions.append("人工意见是否已经逐条核实，并将实质变更纳入新版本重新评审？")
    return dict(verdict="BLOCK" if errors else "REVIEW", blockers=list(dict.fromkeys(errors)),
                questions=questions, checks=checks)
