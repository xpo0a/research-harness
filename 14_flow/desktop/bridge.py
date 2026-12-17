"""Desktop loopback bridge. Data, user actions and REG notes travel separately via SSH."""
import hashlib
import http.server as http
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shlex
import subprocess
import threading
import time

DIR = Path(__file__).resolve().parent
PORT = int(os.getenv("CW_PORT", "18762"))
HOST = "127.0.0.1"
BASE = f"http://{HOST}:{PORT}"
TOKEN = secrets.token_hex(24)
PID_FILE = DIR / ("bridge.pid" if PORT == 18762 else f"bridge-{PORT}.pid")
DISABLE_SYNC = os.environ.get("CW_DISABLE_SYNC", "1") != "0"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
def remote_config(env):
    alias = env.get("CW_SSH_HOST", "")
    root = env.get("CW_REMOTE_ROOT", "")
    python = env.get("CW_REMOTE_PYTHON", "runtime/cwflow/env/bin/python")
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", alias):
        raise ValueError("Set CW_SSH_HOST to an OpenSSH config alias")
    if not root.startswith("/") or not python or any(c in root + python for c in "\n\r\0"):
        raise ValueError("Set CW_REMOTE_ROOT to the absolute server directory and check CW_REMOTE_PYTHON")
    ssh = ["ssh", "-T", "-C", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
           "-o", "ServerAliveInterval=12", "-o", "ServerAliveCountMax=2", alias]
    cmd = "cd " + shlex.quote(root) + " && " + shlex.quote(python) + " -B -u 14_flow/app.py "
    return ssh, cmd


SSH, CMD = [], ""
PLAN_ID = re.compile(r"P-[a-f0-9]{10}")
REVISION = re.compile(r"[a-f0-9]{64}")
MAX_LINE = 64 * 1024 * 1024
_lock = threading.Lock()
_data = {}
_received = 0
_error = ""
_sync = {}
for key in ("reg", "knowledge"):
    _sync.update({key: "同步已停用" if DISABLE_SYNC else "等待数据",
                  key + "ok": DISABLE_SYNC, key + "time": 0})


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def unique_fields(pairs):
    # Never let duplicate keys silently override an action or its result.
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def snapshot():
    with _lock:
        now = time.time()
        b = dict(_sync, received=_received, clock=now,
                 connected=0 <= now - _received < 22 and not _error, error=_error)
        return {**_data, "bridge": b}


def fresh(d, flow=False):
    # Server timestamps may differ substantially from Windows wall clock.
    try:
        b = d["bridge"]
        clock = d["remote_clock"] + b["clock"] - b["received"]
        if not b["connected"] or any(not -5 <= clock - ts < 35 for ts in (d["ts"], d["watch"]["ts"])):
            return False
        if flow:
            f = d["flow"]
            return (not f.get("error") and -5 <= clock - f["ts"] < 90 and
                    isinstance(f["items"], list) and bool(f["items"]))
        return True
    except (KeyError, TypeError, AttributeError):
        return False


def install_frame(line):
    global _data, _received, _error
    if len(line) > MAX_LINE:
        raise ValueError("oversize stream frame")
    d = json.loads(line)
    if not isinstance(d, dict) or not d.get("ts") or not isinstance(d.get("runs"), list):
        raise ValueError("invalid stream frame")
    with _lock:
        _data, _received, _error = d, time.time(), ""


def frames(pipe, q, stopped):
    """Avoid indefinite readline when the remote process hangs but SSH remains alive."""
    try:
        while not stopped.is_set():
            line = pipe.readline(MAX_LINE + 1)
            q.put(line, timeout=5)
            if not line or len(line) > MAX_LINE:
                return
    except (OSError, ValueError, queue.Full):
        return


def collect():
    global _error
    while True:
        try:
            with subprocess.Popen(SSH + [CMD + "stream"], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=FLAGS) as p:
                q = queue.Queue(2)
                stopped = threading.Event()
                threading.Thread(target=frames, args=(p.stdout, q, stopped), daemon=True).start()
                try:
                    while True:
                        line = q.get(timeout=35)
                        if not line:
                            raise EOFError()
                        install_frame(line)
                finally:
                    stopped.set()
                    if p.poll() is None:
                        p.terminate()
        except Exception as exc:
            with _lock:
                _error = "SSH 数据流中断 " + type(exc).__name__
            time.sleep(5)


def run_json(args, obj, timeout=35):
    # Binary stdin/stdout avoids Windows shell command limits and code-page conversions.
    p = subprocess.run(args, input=encode(obj) + b"\n", capture_output=True,
                       timeout=timeout, creationflags=FLAGS)
    if p.returncode:
        # Keep stderr local to the child. It may contain project paths and note text.
        raise RuntimeError("child exit " + str(p.returncode))
    return p.stdout


def remote(op, body):
    if op not in ("review", "revise", "notes", "triage"):
        raise ValueError("unsupported action")
    reply = json.loads(run_json(SSH + [CMD + op], body, timeout=45), object_pairs_hook=unique_fields)
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise ValueError("action rejected")
    if op == "notes":
        return {"ok": True}
    if op == "triage":
        counts = {k: reply.get(k) for k in ("verified", "major", "new", "pending")}
        # Only expose non-negative counts that the browser can represent exactly.
        if (any(type(v) is not int or not 0 <= v < 2**53 for v in counts.values()) or
                counts["new"] > counts["verified"]):
            raise ValueError("invalid triage counts")
        return {"ok": True, **counts}
    i = reply.get("id", body["id"] if op == "review" else "")
    if not isinstance(i, str) or not PLAN_ID.fullmatch(i) or (op == "review" and i != body["id"]):
        raise ValueError("invalid response identifier")
    return {"ok": True, "id": i}


def mark(name, message, success):
    with _lock:
        _sync[name] = message
        _sync[name + "ok"] = success
        if success:
            _sync[name + "time"] = time.time()


def fingerprint(payload):
    return hashlib.sha256(encode(payload)).digest()


class RegSync:
    """Serialize vault operations. Never send the whole note or review text back."""
    def __init__(self):
        self.regkey = self.noteskey = None
        self.last_reg = self.last_notes = 0

    def legacy(self, d):
        key = fingerprint(([(r["id"], r["state"], r.get("done"), r.get("total"))
                            for r in d["runs"] if not r.get("historical")],
                           [(p["id"], p["state"], p["revision"], p.get("agent_review")) for p in d["plans"]],
                           d["watch"]["active"]))
        if key != self.regkey or time.monotonic() - self.last_reg >= 300:
            run_json(["node", str(DIR / "sync.cjs")],
                     {k: d[k] for k in ("runs", "plans", "watch")})
            self.regkey, self.last_reg = key, time.monotonic()
            mark("reg", "同步正常", True)

    def workflow(self, d):
        if not fresh(d, flow=True):
            mark("knowledge", "工作流缺失或过期，已暂停同步", False)
            return
        # Check for manual edits even if there were no changes on the remote host.
        reply = json.loads(run_json(["node", str(DIR / "knowledge.cjs")], d["flow"]))
        notes = reply["notes"]
        ids = {p["id"] for p in d["flow"]["items"]}
        if not reply["node"] or not isinstance(notes, list) or len(notes) > 512:
            raise ValueError("invalid notes list")
        for n in notes:
            if (not isinstance(n, dict) or set(n) != {"id", "text"} or n["id"] not in ids or
                    not isinstance(n["text"], str) or not n["text"].strip() or len(n["text"]) > 500):
                raise ValueError("invalid note")
        key = fingerprint(notes)
        if key != self.noteskey or time.monotonic() - self.last_notes >= 300:
            remote("notes", {"notes": notes})
            self.noteskey, self.last_notes = key, time.monotonic()
        mark("knowledge", "同步正常", True)

    def once(self):
        for name, fn in (("reg", self.legacy), ("knowledge", self.workflow)):
            d = snapshot()
            if not fresh(d):
                mark(name, "等待有效采样", False)
                if name == "reg":
                    self.regkey = None
                continue
            try:
                fn(d)
            except Exception as exc:
                if name == "reg":
                    self.regkey = None
                mark(name, "同步失败，请检查插件和连接", False)
                print("REG", name, type(exc).__name__, flush=True)


def sync():
    state = RegSync()
    while True:
        t = time.monotonic()
        state.once()
        time.sleep(max(1, 30 - (time.monotonic() - t)))


def require_triage(d):
    triage = d.get("triage")
    version = triage.get("version") if isinstance(triage, dict) else None
    if not isinstance(version, str) or not version.strip() or triage.get("error"):
        raise RuntimeError("triage unavailable")


def validate(op, body, d):
    if op == "triage":
        if body != {"scope": "routine"}:
            raise ValueError()
        if not fresh(d, flow=True):
            raise RuntimeError()
        require_triage(d)
        return body
    if op not in ("review", "revise") or not isinstance(body, dict):
        raise ValueError()
    field = "decision" if op == "review" else "feedback"
    if set(body) != {"id", "revision", field} or not all(isinstance(v, str) for v in body.values()):
        raise ValueError()
    i, rev = body["id"], body["revision"]
    if not PLAN_ID.fullmatch(i) or not REVISION.fullmatch(rev) or i != "P-" + rev[:10]:
        raise ValueError()
    if not fresh(d, flow=True):
        raise RuntimeError()
    state = "PENDING" if op == "review" else "RETURNED"
    plan = [p for p in d["plans"] if p.get("id") == i]
    items = [p for p in d["flow"]["items"] if p.get("id") == i]
    if (len(plan) != 1 or len(items) != 1 or plan[0].get("state") != state or
            items[0].get("review") != state or plan[0].get("revision") != rev or
            items[0].get("revision") != rev):
        raise RuntimeError()
    row = items[0]
    if op == "review":
        if body[field] not in ("approve", "return"):
            raise ValueError()
        require_triage(d)
        review = plan[0].get("agent_review")
        if not isinstance(review, dict) or review.get("kind") != "MAJOR":
            raise RuntimeError()
        if body[field] == "approve" and (row.get("phase") != "REVIEW" or
                                          row.get("critique", {}).get("verdict") != "REVIEW" or row.get("error")):
            raise RuntimeError()
    else:
        if row.get("phase") != "RETURNED" or row.get("child"):
            raise RuntimeError()
        if not body[field].strip() or len(body[field]) > 500:
            raise ValueError()
        body[field].encode("utf-8")
    return body


class App(http.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, code=200, mime="application/json"):
        b = obj if isinstance(obj, bytes) else encode(obj)
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.headers.get_all("Host") != [BASE[7:]]:
            return self.reply({}, 403)
        if self.path == "/":
            return self.reply((DIR / "index.html").read_bytes().replace(b"__SESSION__", TOKEN.encode()),
                              mime="text/html")
        if self.path == "/data":
            return self.reply(snapshot())
        if self.path == "/favicon.ico":
            return self.reply(b"", 204)
        return self.reply({}, 404)

    def do_POST(self):
        try:
            self.connection.settimeout(8)
            if (len(self.headers.get_all("Content-Type", [])) != 1 or
                    self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers or
                    len(self.headers.get_all("Content-Length", [])) != 1):
                raise ValueError()
            length = int(self.headers["Content-Length"])
            if not 1 <= length <= 8192:
                raise ValueError()
            # Drain the bounded body first to avoid a TCP reset on early rejection on Windows.
            raw = self.rfile.read(length)
            if (self.path not in ("/review", "/revise", "/triage") or self.headers.get_all("Host") != [BASE[7:]] or
                    self.headers.get_all("Origin") != [BASE] or self.headers.get_all("X-CW") != [TOKEN]):
                return self.reply({}, 403)
            if len(raw) != length:
                raise ValueError()
            op = self.path[1:]
            body = validate(op, json.loads(raw, object_pairs_hook=unique_fields), snapshot())
        except (TypeError, ValueError, OSError, RecursionError):
            return self.reply({"error": "请求格式有误"}, 400)
        except (KeyError, AttributeError, RuntimeError):
            return self.reply({"error": "请刷新，核对工作流、版本和评审条件"}, 409)
        try:
            result = remote(op, body)
        except Exception:
            return self.reply({"error": "服务器决定未确认，请先刷新核对状态"}, 409)
        return self.reply(result)


if __name__ == "__main__":
    SSH, CMD = remote_config(os.environ)
    server = http.ThreadingHTTPServer((HOST, PORT), App)
    PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    for task in ([collect] if DISABLE_SYNC else [collect, sync]):
        threading.Thread(target=task, daemon=True).start()
    server.serve_forever()
