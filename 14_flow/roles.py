"""Deterministic proposal roles. No I/O, approvals, task submission or result validation.

The input contract follows 13_ops/research.py. Statements in hypotheses are
prospective claims to test. Only archived counts supplied in context can
appear as observations. Human text is never interpreted as a command.
"""
import re


# H IDs are local to one plan revision. Preserve them when appending checks.
_TOPICS = {
    "external": (
        ("batch", "总体配对改善可跨独立采集批次重现。",
         "表观改善依赖已展示批次的构成或记录复用。",
         "排除所有已暴露记录后，若独立批次的改善上界低于预定最小效应，则否定可迁移的有效改善。"),
        ("tradeoff", "在同一资源预算下，总体改善与分组损失上限可以同时满足。",
         "总体改善伴随分组损失或额外成本增加。",
         "任一分组损失下界超过冻结容忍界，或独立额外成本超出预设预算，即否定同时满足。"),
    ),
    "sensitivity": (
        ("record", "存在一条对主指标变化具有主导影响的记录。",
         "单条记录的影响均小，升幅主要来自全池共同变化。",
         "若逐条剔除后的最大绝对变化仍低于预定影响界，则排除单条记录主导。"),
        ("block", "同一采集时间块内多条记录的共同影响主导升幅。",
         "不同时间块贡献相近，观察到的差异来自剔除后的样本量变化。",
         "若完整剔除各时间块的影响与同规模跨块对照均在预设等效界内，则不支持时间块集中解释。"),
    ),
    "diagnosis": (
        ("input", "首次失败可由特定输入分片稳定触发。",
         "同版本下的失败与输入身份无关，受运行条件影响。",
         "若匹配条件下异常分片与对照分片的同类失败率差落入预设等效区间，则排除该分片的特异作用。"),
        ("environment", "故障随环境或并发条件改变。",
         "在相同输入上，固定程序逻辑会稳定触发同一故障。",
         "若只改变预先指定的环境因素后，同一失败签名与复现率仍满足等效标准，则排除该因素。"),
    ),
    "replication": (
        ("recount", "冻结清单可独立复算出相同主统计量。",
         "部分差异来自漏项、重复计入或分母选择。",
         "如任务标识集合或分母不符，或复算差异超过冻结容差，判定复算不一致。"),
        ("stability", "结论在预先指定的分组与随机性检查下稳定。",
         "结论由特定记录组或单个随机实现主导。",
         "任一预注册扰动使主效应跨越决策界，或超过约定敏感性范围，则停止稳定性声明。"),
    ),
}

# Each arm is a comparison in a proposal, never a new job.
_ARMS = {
    "external": (
        "对照组用冻结的基准 规则，在未暴露批次上按记录配对。",
        "比较组用冻结的候选规则，在同一批次、同一记录与同一任务上配对。",
        "独立样本检查组在相同资源预算下核对两组，禁止从评价集反向调整工作点。",
    ),
    "sensitivity": (
        "以开发集 全池汇总为只读基准。",
        "逐记录剔除，按原规则重算分层升幅并记录有效分母。",
        "按预先定义的时间块整体剔除，与剔除同等规模的跨块记录组配对比较。",
    ),
    "diagnosis": (
        "先用只读日志定位首个异常分片并固定失败签名与最小输入。",
        "另获授权后，在隔离目录内用同版本、同配置比较异常分片与匹配的正常分片。",
        "固定分片，按事前约定每次只改变一个环境因素，保留完整尝试计数。",
    ),
    "replication": (
        "以归档的原始任务清单、分母和结果为基准。",
        "从逐任务凭据独立构造清单并复算，不复用原汇总代码。",
        "对预先指定的记录组做敏感性分析，涉及新随机实现时另报运行预算。",
    ),
}

_CHECKS = {
    "external": (
        "核对训练、开发、确认和已展示名单，排除身份或用途不明的记录。已暴露样本 不进入新的确认集。",
        "独立校准集与盲评集按采集批次隔离。以记录为推断单位并处理批次内相关，按记录级方差设计样本量。",
        "先冻结唯一主要终点、最低有意义差异、分组容忍界、资源预算和不确定性方法，再解盲。证据不足保留未决。",
    ),
    "sensitivity": (
        "只使用已有 开发集 汇总，不接触新确认数据，不推断外部收益。",
        "保持原分层配额和时间分组。记录剔除后配额不足时报告缺口，不补入其他来源。",
        "分别预定剔除影响界、对照组匹配方法、时间块定义和容许缺失率。原升幅参考界不能直接充当剔除影响界。",
    ),
    "diagnosis": (
        "固定入口版本、输入身份、随机域与环境清单。区分原始异常与连带报错。",
        "事前约定复现次数、同类失败签名、等效界和停止预算。不干预原运行，缺日志时只列缺口。",
    ),
    "replication": (
        "按任务身份做双向差集、查重、核对缺失与有效分母，原始判决和汇总分开取证。",
        "冻结容差、分组、随机域与稳定性判据。复算一致仍需独立验收，不能直接升级为论文结论。",
    ),
}


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _topic(plan):
    topic = _text(plan["body"].get("topic"))
    return topic if topic in _TOPICS else "replication"


def hypotheses(plan: dict, context: dict) -> list[dict]:
    """Propose separable alternatives before reading any untrusted review notes."""
    topic = _topic(plan)
    return [
        dict(id=f"{topic}-{key}", claim=claim, rival=rival, falsifier=falsifier)
        for key, claim, rival, falsifier in _TOPICS[topic]
    ]


def _human_checks(context):
    """Turn suggestions into bounded review questions. Keep their verbatim text upstream."""
    notes = context.get("notes") or []
    items = [("评审意见", _text(context.get("feedback")))]
    if isinstance(notes, list):
        items.append(("REG 备注", " ".join(_text(n) for n in notes)))
    checks = []
    for source, text in items:
        if not text:
            continue
        matches = []
        for pattern, request in (
            ("分母|漏项|计数|缺失", "列出纳入、排除和缺失的逐项清单"),
            ("泄漏|划分|独立|重叠|暴露|重复", "补充记录身份交叉核验表"),
            ("分层|分组|批次|时间块", "在看结果前列出分组规则和每组有效样本量"),
            ("误报|报警|门限|阈值", "单列校准来源、比较口径与冻结依据"),
            ("容差|方差|置信|显著|功效", "明确估计单位、差异界值与区间方法"),
            ("复算|复现|随机|种子", "独立登记复核入口、环境与随机域"),
            ("成本|资源|预算|GPU|CPU", "明确计算需求、预算上限与中止条件"),
        ):
            if re.search(pattern, text, re.I):
                matches.append(request)
        checks.append(f"待核对{source}。" + "。".join(matches or ["逐条对照原文说明采纳或退回理由"]) + "。")
    return checks


def design(plan: dict, context: dict, hypotheses: list[dict]) -> dict:
    """Combine topic-specific arms with the frozen proposal and review checklist."""
    body = plan["body"]
    topic = _topic(plan)
    controls = list(_CHECKS[topic])
    if _text(body.get("topic")) not in _TOPICS:
        controls.append("课题类型未识别，仅建议先核查凭据。待人工确认适用性后再设计实验。")
    for field in ("cohort", "check"):
        if _text(body.get(field)):
            controls.append(_text(body[field]))
    controls.extend(_human_checks(context))
    controls.extend(f"{h['id']} 的反证条件。{h['falsifier']}" for h in hypotheses)
    missing = [k for k in ("question", "endpoint", "stop", "budget") if not _text(body.get(k))]
    stop = _text(body.get("stop"))
    if missing:
        stop = "计划缺少 " + "、".join(missing) + "，补齐并复审前暂停。" + stop
    return dict(
        question=_text(body.get("question")) or "研究问题待确认",
        arms=list(_ARMS[topic]),
        endpoint=_text(body.get("endpoint")) or "评价终点待冻结",
        controls=controls,
        stop=stop,
        budget=_text(body.get("budget")) or "预算待评审",
    )
