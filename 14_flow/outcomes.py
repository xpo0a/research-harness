"""Read-only checks of one CW managed job. COMPLETE is a process-level result.

The caller constructs run_dir from its trusted runtime/runs root and the run ID.
No log lines, submitted arguments, paths or free-text experiment fields are public.
"""
import json
import math
import os
import re
import stat
import time
from pathlib import Path


_LIMIT = 1 << 20
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_METRIC = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,47}")
_PRIVATE = re.compile(r"secret|password|token|auth|cookie|key|user|credential|phone|address", re.I)
_DONE = ("completed", "done", "finished", "processed", "current", "step", "epoch")
_TOTAL = ("total", "total_tasks", "steps", "max_steps", "epochs")
_ERRORS = ("difference_count", "independent_difference_count", "failed_count", "errors")
_FIX_PROGRESS = "核对冻结任务清单、计数单位和最近一次原子写入的进度。"
_FIX_PROCESS = "核对原进程组、退出码和调度记录，确认是否仍在运行，避免重复提交。"
_FIX_SOURCE = "核对运行编号、请求快照和文件来源，保留原始凭据。"


def _number(value):
    return (type(value) is int and abs(value) <= 2**53 - 1
            or type(value) is float and math.isfinite(value))


def _integer(value):
    return _number(value) and abs(value) <= 2**53 - 1 and int(value) == value


def _object(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate key")
    return obj


def _float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite value")
    return value


def _read(folder, name):
    """Read only bounded regular files. Reject links, pipes and ambiguous JSON."""
    path = folder / name
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > _LIMIT:
        raise ValueError("unsafe evidence")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not os.path.samestat(before, opened) or not stat.S_ISREG(opened.st_mode):
            raise ValueError("evidence changed")
        raw = handle.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("large evidence")
    obj = json.loads(raw, object_pairs_hook=_object, parse_float=_float, parse_constant=_float)
    if not isinstance(obj, dict):
        raise ValueError("expected object")
    return obj


def _count(obj, names):
    values = [obj[k] for k in names if k in obj]
    if not values:
        return None
    if any(not _integer(v) or v < 0 or v != values[0] for v in values):
        raise ValueError("invalid or conflicting counts")
    return int(values[0])


def _metrics(result):
    explicit = "metrics" in result
    src = result.get("metrics", result)
    if not isinstance(src, dict):
        raise ValueError("invalid metrics")
    selected = {}
    for key, value in src.items():
        if not explicit and key in (*_DONE, *_TOTAL, *_ERRORS, "exit_code", "run_id", "pid"):
            continue
        if not _METRIC.fullmatch(key) or _PRIVATE.search(key):
            continue
        if _number(value):
            selected[key] = value
        elif explicit:
            raise ValueError("non-numeric metric")
    if len(selected) > 64:
        raise ValueError("excessive metric count")
    return selected


def analyze(job, run_dir):
    """Return a JSON-safe diagnosis without mutating the job, files or scheduler."""
    findings, next_steps, metrics = [], [], {}

    def issue(message, step):
        if message not in findings:
            findings.append(message)
        if step not in next_steps:
            next_steps.append(step)

    def report(status, summary):
        return dict(status=status, summary=summary, findings=findings,
                    next_steps=next_steps, metrics=metrics if status == "COMPLETE" else {})

    if not isinstance(job, dict) or not isinstance(job.get("id"), str) or not _ID.fullmatch(job["id"]):
        issue("作业编号无效。", _FIX_SOURCE)
        return report("INVESTIGATE", findings[0])
    try:
        folder = Path(run_dir)
        if (".." in folder.parts or folder.name != job["id"]
                or any(p.is_symlink() for p in [folder, *folder.parents])
                or folder.resolve() != folder.absolute()):
            raise ValueError("unexpected path")
    except (OSError, RuntimeError, TypeError, ValueError):
        issue("运行目录与作业编号不符或存在路径重定向。", _FIX_SOURCE)
        return report("INVESTIGATE", findings[0])

    state = job.get("state")
    if not isinstance(state, str):
        state = "UNKNOWN"
    active = state in ("QUEUED", "STARTING", "RUNNING")
    final = state == "FINISHED"
    if job.get("alerts"):
        issue("调度器记录了作业异常。", "核对该编号的守护告警和首次异常时间。")
    if state == "BLOCKED":
        issue("调度器阻止了启动。", "检查协议版本、入口文件指纹和依赖环境。")
    elif state == "FAILED":
        issue("作业执行失败。", "在服务器本地核查脚本首个异常及资源使用记录。")
    elif state == "UNVERIFIED":
        issue("进程已结束，退出凭据或计数未通过调度检查。", _FIX_PROCESS)
    elif not active and not final:
        issue("运行已停止或进程状态不确定。", _FIX_PROCESS)

    code = job.get("exit_code")
    if final and type(code) is not int:
        issue("缺少可靠的退出码。", _FIX_PROCESS)
    if code is not None and (type(code) is not int or code != 0 or active):
        if type(code) is int and code in (-9, 137):
            issue("进程可能遭到强制终止。", "检查内存上限、系统终止记录及外部停止事件。")
        else:
            issue("退出码异常或与作业状态矛盾。", _FIX_PROCESS)

    total = job.get("total")
    if not _integer(total) or total < 1:
        issue("提交总数无效。", _FIX_PROGRESS)
        return report("INVESTIGATE", findings[0])
    done = job.get("done")
    if done is not None and (not _integer(done) or not 0 <= done <= total):
        issue("调度计数无效。", _FIX_PROGRESS)
    if final and done != total:
        issue("调度完成数与提交总数不一致。", _FIX_PROGRESS)

    now = time.time()
    start, timeout = job.get("started"), job.get("timeout")
    if _number(start) and _number(timeout):
        end = now if active else job.get("ended")
        if _number(end) and end - start > timeout:
            issue("作业超过提交时限。", "核对耗时、资源等待和最后完成的分片，评估预算。")
    if state == "RUNNING" and _number(job.get("stall")):
        latest = job.get("advanced", job.get("updated", start))
        if _number(latest) and now - latest > job["stall"]:
            issue("作业超过无进展时限。", "比对控制器心跳、最后进度与实际资源活动。")

    if state == "QUEUED":
        if folder.exists():
            issue("排队作业已有运行目录，存在编号冲突风险。", _FIX_SOURCE)
    elif state != "BLOCKED":
        if not folder.is_dir():
            issue("运行目录缺失。", _FIX_SOURCE)
        else:
            def artifact(name, required):
                try:
                    return _read(folder, name)
                except FileNotFoundError:
                    if required:
                        issue(name + " 缺失。", _FIX_SOURCE)
                except (OSError, ValueError, RecursionError, OverflowError):
                    issue(name + " 无法安全解析。", "检查文件类型、大小及 JSON 格式，保留原件。")
                return None

            request = artifact("request.json", "sha" in job)
            if request is not None:
                keys = ("id", "plan", "revision", "sha", "program", "args", "total")
                if any(key in job and request.get(key) != job[key] for key in keys):
                    issue("原始请求与当前作业不匹配。", _FIX_SOURCE)
            progress = artifact("progress.json", final or done is not None)
            result = artifact("result.json", False) if not active else None
            for record in (progress, result):
                if record is None:
                    continue
                if record.get("run_id", job["id"]) != job["id"]:
                    issue("记录中的运行编号不匹配。", _FIX_SOURCE)
                if record.get("deviation", False) is not False or record.get("checks_passed", True) is not True:
                    issue("实验报告偏差或自检未通过。", "按冻结协议复核偏差指标和容许范围。")
                if any(not _integer(record[k]) or record[k] != 0 for k in _ERRORS if k in record):
                    issue("失败计数或独立差异计数异常。", "定位失败分片并核对独立检查凭据。")
                for field in ("state", "status"):
                    if field in record:
                        value = str(record[field]).upper()
                        if value in ("FAILED", "ERROR", "STOPPED", "CANCELLED") or (
                            final and value not in ("SUCCESS", "DONE", "PASS", "FINISHED", "COMPLETED", "COMPLETE")
                        ):
                            issue("实验自报状态与正常完成条件不一致。", _FIX_PROCESS)
                try:
                    count, expected = _count(record, _DONE), _count(record, _TOTAL)
                    if count is None and "verified_new" in record and "reused" in record:
                        count = _count(record, ("verified_new",)) + _count(record, ("reused",))
                    if expected is not None and expected != total:
                        issue("实验报告总数偏离提交总数。", _FIX_PROGRESS)
                    if count is not None and (count > total or (final and count != total)):
                        issue("实验完成数越界或不完整。", _FIX_PROGRESS)
                    if final and record is progress and count is None:
                        issue("缺少最终进度计数。", _FIX_PROGRESS)
                except ValueError:
                    issue("实验计数存在冲突或格式错误。", _FIX_PROGRESS)
            if result is not None:
                try:
                    metrics = _metrics(result)
                except ValueError:
                    issue("可选结果指标格式无效。", "核对指标定义、数值有限性和导出格式。")
    if findings:
        return report("INVESTIGATE", findings[0] + " 需人工核查。")
    if active:
        return report("WAIT", {"QUEUED": "正在排队。", "STARTING": "正在启动。",
                               "RUNNING": "运行中，等待最终凭据。"}[state])
    next_steps.append("独立核对样本身份、评价口径及统计证据后，再判断能否引用。")
    return report("COMPLETE", f"进程正常退出，计数 {int(total)}/{int(total)}。尚未完成科研验收。")
