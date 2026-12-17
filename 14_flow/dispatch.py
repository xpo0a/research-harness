"""Idempotent handoff of an explicitly authorised request to the CW scheduler.

The caller owns execution authorisation. This module only validates the frozen
request and the Harness review. It never discovers programs or starts a process.
"""
import hashlib
import json
import re
from types import FunctionType, SimpleNamespace


_FIELDS = {"id", "plan", "revision", "program", "sha", "arguments",
           "cores", "gpus", "ram", "vram", "total", "timeout", "stall"}
_SHA = re.compile(r"[0-9a-f]{64}")
_STATES = {"QUEUED", "STARTING", "RUNNING", "FINISHED", "FAILED", "BLOCKED",
           "UNKNOWN", "UNVERIFIED", "STOPPED"}


def _validate(cw, request):
    cw.need(type(request) is dict and set(request) == _FIELDS, "Incomplete or extra request fields")
    r = request.copy()
    for key in ("id", "program", "plan"):
        cw.need(type(r[key]) is str, "Expected a plain identifier")
        cw.safe_id(r[key])
    cw.need(r["program"].endswith(".py"), "Require a Python entry point")
    for key in ("sha", "revision"):
        cw.need(type(r[key]) is str and _SHA.fullmatch(r[key]), "Require full lowercase SHA-256")
    cw.need(r["plan"] == "P-" + r["revision"][:10], "Plan and revision differ")
    args = r["arguments"]
    cw.need(type(args) is list and all(type(a) is str and "\0" not in a for a in args),
            "Expected a list of argument strings")
    r["arguments"] = args.copy()
    cw.need(len(json.dumps(args, ensure_ascii=False).encode()) <= 65536,
            "Arguments exceed 64 KiB")
    for key in ("cores", "gpus", "ram", "vram", "total", "timeout", "stall"):
        cw.need(type(r[key]) is int, "Expected integer " + key)
    cw.need(0 <= r["cores"] <= 128 and 0 <= r["gpus"] <= 2 and r["ram"] > 0
            and 0 <= r["vram"] <= 80 and (not r["gpus"] or r["vram"] > 0),
            "Invalid resource request")
    cw.need(r["total"] > 0 and r["timeout"] >= 30 and r["stall"] >= 15,
            "Invalid progress or time limit")
    return r


def _paths(cw, r):
    job = cw.jobfile(r["id"])
    plan = cw.planfile(r["plan"])
    work = cw.D / "runs" / r["id"]
    for path in (cw.D, cw.D / "db.lock", plan.parent, plan, job.parent, job,
                 work.parent, work, cw.O, cw.O / "programs"):
        cw.need(not path.is_symlink(), "Symlink in dispatch path")
    return job


def _check_plan(cw, r):
    plan = cw.read_small(cw.planfile(r["plan"]))
    cw.need(plan.get("id") == r["plan"], "Plan identity mismatch")
    cw.checked_plan(r["plan"], r["revision"])


def _match(cw, expected, record):
    # JSON digests distinguish bools from ints, and preserve argument order.
    actual = {k: record.get(k) for k in expected}
    cw.need(cw.digest(actual) == cw.digest(expected), "Run ID has a different request")
    cw.need(record.get("state") in _STATES, "Unrecognised job state")


def enqueue(cw, request: dict) -> dict:
    """Replay by stable run ID. A persisted failure is never automatically retried."""
    r = _validate(cw, request)
    expected = r.copy()
    expected["args"] = expected.pop("arguments")
    job = _paths(cw, r)

    def receipt(reused):
        record = cw.read_small(job)
        _match(cw, expected, record)
        cw.need(len(json.dumps(record, ensure_ascii=False).encode()) <= 1048576,
                "Queue record is too large")
        return {"id": r["id"], "state": record["state"], "reused": reused}

    with cw.lock("db"):
        _check_plan(cw, r)
        if job.exists():
            return receipt(True)

    src = cw.script(r["program"])
    cw.need(hashlib.sha256(src.read_bytes()).hexdigest() == r["sha"], "Entry point SHA changed")

    def guarded_save(path, record):
        # Runs inside submit's db lock, after submit reads the actual source SHA.
        cw.need(path == _paths(cw, r) and record.get("state") == "QUEUED", "Unexpected queue write")
        _check_plan(cw, r)
        _match(cw, expected, record)
        cw.save(path, record)

    # Existing cw.submit has no pre-commit hook. Bind only this invocation to
    # guarded_save, leaving the active controller and global cw.save untouched.
    native = cw.submit
    cw.need("save" in native.__code__.co_names, "Unsupported CW submit implementation")
    submit = FunctionType(native.__code__, {**native.__globals__, "save": guarded_save},
                          native.__name__, native.__defaults__, native.__closure__)
    try:
        submit(SimpleNamespace(**r))
    except ValueError:
        # Another worker may have won the race between the two db locks.
        with cw.lock("db"):
            _paths(cw, r)
            if not job.exists():
                raise
            _check_plan(cw, r)
            return receipt(True)
    return receipt(False)
