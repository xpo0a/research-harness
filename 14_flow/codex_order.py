"""Operator-only order. Codex receives three counts and has no dispatch authority."""
import hashlib
import json
import time


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate request field")
    return data


def _preflight(cw, engine, request):
    plan = engine.validate(request["plan"], request["revision"])
    cw.need(plan["state"] == "APPROVED" and plan["id"] == request["plan"]
            and plan["revision"] == request["revision"], "Exact plan approval required")
    cw.need(not engine.scopes.hold(plan)
            and plan["body"].get("topic") not in ("restricted", "external"),
            "Separate eligibility or protocol gate required")
    for name in ("snapshot.json", "watch.json"):
        stamp = cw.D / name
        cw.need(not stamp.is_symlink(), "Invalid heartbeat path")
        ts = cw.load(stamp).get("ts")
        cw.need(type(ts) in (int, float) and -5 <= time.time() - ts < 35,
                "Harness heartbeat missing")


def _budget(cw, request, ask):
    counts = {k: request[k] for k in ("cores", "gpus", "timeout")}
    expected = {"cpu_seconds": counts["cores"] * counts["timeout"],
                "gpu_seconds": counts["gpus"] * counts["timeout"]}
    schema = {"type": "object", "additionalProperties": False, "required": list(expected),
              "properties": {k: {"type": "integer"} for k in expected}}
    prompt = ("仅核算 cpu_seconds=cores*timeout 和 gpu_seconds=gpus*timeout。"
              "不使用工具，不访问文件，不生成命令或计划。只返回指定 JSON 对象。输入 "
              + json.dumps(counts, separators=(",", ":")))
    reply = ask("codex", prompt, schema)
    cw.need(type(reply) is dict and reply.keys() == expected.keys()
            and all(type(reply[k]) is int and reply[k] == v for k, v in expected.items()),
            "Codex budget verification failed")
    return expected


def execute(cw, engine, raw: bytes, confirmed: str, ask):
    """Bind each run ID to the operator's exact bytes. Only engine.authorize may queue it."""
    cw.need(type(raw) is bytes and 0 < len(raw) <= 65536 and type(confirmed) is str
            and hashlib.sha256(raw).hexdigest() == confirmed, "Request digest mismatch")
    request = engine.dispatch._validate(cw, json.loads(raw, object_pairs_hook=_unique))
    job = engine.dispatch._paths(cw, request)
    rid = request["id"]
    folder = cw.D / "cwflow" / "codex_orders"
    path = folder / (rid + ".json")
    cw.need(not any(p.is_symlink() for p in (folder.parent, folder, path.with_suffix(".lock"))),
            "Invalid order directory or lock")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    def save(record):
        cw.save(path, dict(record, seal=cw.digest(record)))

    # Serialize only this ID. Never hold the scheduler or workflow lock across inference.
    with cw.lock("cwflow/codex_orders/" + rid):
        _preflight(cw, engine, request)
        cw.need(not path.is_symlink(), "Invalid order receipt")
        if path.exists():
            record = cw.read_small(path)
            seal = record.pop("seal", None)
            cw.need(seal == cw.digest(record) and record["request_sha256"] == confirmed
                    and record["id"] == rid and record["revision"] == request["revision"],
                    "Order receipt conflict")
            if job.exists():
                current = cw.read_small(job)
                expected = request.copy()
                expected["args"] = expected.pop("arguments")
                engine.dispatch._match(cw, expected, current)
                replay = dict(id=rid, state=current["state"], reused=True)
                if record["queue"] is None:
                    save(dict(record, queue=replay, queued_at=time.time()))
                return replay
            cw.need(record["queue"] is None, "Missing previously submitted job")
        else:
            budget = _budget(cw, request, ask)
            record = dict(role="codex", id=rid, request_sha256=confirmed,
                          revision=request["revision"], budget=budget, at=time.time(), queue=None)
            save(record)

        # The model may have taken minutes. Re-read both heartbeats and the full approval.
        _preflight(cw, engine, request)
        result = engine.authorize(request)
        save(dict(record, queue=result, queued_at=time.time()))
        return result
