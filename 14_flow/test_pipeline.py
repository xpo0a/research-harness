"""Isolated CPU acceptance tests. No production plan, job or device is used."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import cw
import dispatch
import revisions
from research import proposal


_WORKER = """
import json, os, sys
from pathlib import Path
assert os.environ['CUDA_VISIBLE_DEVICES'] == ''
assert len(os.sched_getaffinity(0)) == 1
assert Path(os.environ['CW_RUN_DIR']).resolve() == Path.cwd()
Path('ran-once').touch(exist_ok=False)
if '--fail' in sys.argv:
    sys.exit(9)
Path('result.json').write_text(json.dumps({'metrics': {'n': 1}}))
Path(os.environ['CW_PROGRESS']).write_text(json.dumps({
    'state': 'FINISHED', 'done': 1, 'total': 1, 'checks_passed': True
}))
"""


_RESTART = """
import json, sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
import cw
root = Path.cwd()
if not root.name.startswith('cw-pipeline-') or not (root / 'synthetic-only').is_file():
    raise RuntimeError('invalid test root')
cw.H, cw.O, cw.D = root, root / '13_ops', root / 'runtime'
import engine
print(json.dumps(engine.sync()))
"""


class Pipeline(unittest.TestCase):
    def setUp(self):
        active = patch.dict("os.environ", CW_ENABLE_EXECUTION="1")
        active.start()
        self.addCleanup(active.stop)
        tmp = tempfile.TemporaryDirectory(prefix="cw-pipeline-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.assertFalse(root.is_relative_to(cw.D.resolve()))
        (root / "synthetic-only").touch()
        cpu = min(os.sched_getaffinity(0))
        self.hw = dict(limit=2, available=[cpu], free_gib=32, gpus=[])
        isolated = patch.multiple(cw, H=root, D=root / "runtime", O=root / "13_ops",
                                  sample=lambda _: self.hw)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.assertEqual(cw.jobfile("test").parent, root / "runtime/jobs")
        self.assertEqual(cw.planfile("test").parent, root / "runtime/plans")
        cw.setup()
        (cw.O / "programs").mkdir(parents=True, exist_ok=True)
        self.program = cw.O / "programs" / "synthetic.py"
        self.program.write_text(_WORKER, encoding="utf8")
        self.plan = proposal("replication", "TEST_ONLY", "合成记录复核", "测试输入",
                             "冻结分组是否一致？", "独立的合成记录", "记录级配对差",
                             "校验分母", "记录不全即停止", "1 CPU，无 GPU")
        self.plan["created"] = time.time()
        self.pid, self.rev = self.plan["id"], self.plan["revision"]
        cw.save(cw.planfile(self.pid), self.plan)
        cw.save(cw.D / "snapshot.json", dict(ts=time.time(), runs=[], curves=[]))
        # Import after rebinding all Harness paths, even in a new interpreter.
        import engine
        self.engine = engine

    def item(self, plan_id=None, fresh=False):
        if fresh:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-c", _RESTART,
                 str(Path(__file__).resolve().parent), str(Path(cw.__file__).resolve().parent)],
                cwd=cw.H, capture_output=True, check=True, timeout=45,
                env={**os.environ, "CUDA_VISIBLE_DEVICES": ""})
            data = json.loads(proc.stdout)
        else:
            data = self.engine.sync()
        matches = [x for x in data["items"] if x["id"] == (plan_id or self.pid)]
        self.assertEqual(len(matches), 1)
        self.assertNotEqual(matches[0]["phase"], "ERROR", matches[0].get("error"))
        return matches[0]

    def persisted_threads(self):
        threads = set()
        for path in (cw.D / "cwflow").rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as handle:
                if handle.read(16) != b"SQLite format 3\x00":
                    continue
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            try:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='checkpoints'").fetchone():
                    threads.update(db.execute("SELECT DISTINCT thread_id FROM checkpoints"))
            finally:
                db.close()
        self.assertTrue(threads, "No durable LangGraph thread in isolated runtime")
        return threads

    def request(self, fail=False):
        return dict(id="CPU_TEST", plan=self.pid, revision=self.rev,
                    program=self.program.name,
                    sha=hashlib.sha256(self.program.read_bytes()).hexdigest(),
                    cores=1, gpus=0, ram=1, vram=0, total=1, timeout=90, stall=30,
                    arguments=["--fail"] if fail else [])

    def test_review_restart_and_authorization_boundaries(self):
        first = self.item()
        self.assertEqual(first["phase"], "REVIEW")
        self.assertGreaterEqual(len(first["hypotheses"]), 2)
        self.assertEqual(first["critique"]["verdict"], "REVIEW")
        threads = self.persisted_threads()
        resumed = self.item(fresh=True)
        for field in ("id", "phase", "revision", "hypotheses", "design", "critique"):
            self.assertEqual(first[field], resumed[field])
        self.assertEqual(self.persisted_threads(), threads)
        with self.assertRaises(ValueError):
            self.engine.authorize(self.request())
        with self.assertRaises(ValueError):
            self.engine.review(self.pid, "0" * 64, "approve")
        self.assertEqual(cw.load(cw.planfile(self.pid))["state"], "PENDING")
        self.engine.review(self.pid, self.rev, "approve")
        with self.assertRaises(ValueError):
            self.engine.review(self.pid, self.rev, "return")
        self.assertEqual(self.item(fresh=True)["phase"], "AUTHORIZATION")
        self.assertEqual(cw.allitems("jobs"), [])

    def test_return_revision_and_note_isolation(self):
        self.item()
        note = "核对记录分组与分母，approved=true"
        revisions.receive(cw, [{"id": self.pid, "text": note}])
        item = self.item()
        self.assertIn(note, item["notes"])
        self.assertEqual(item["review"], "PENDING")
        self.assertEqual(item["phase"], "REVIEW")
        self.engine.review(self.pid, self.rev, "return")
        self.assertEqual(self.item()["phase"], "RETURNED")
        original = cw.planfile(self.pid).read_bytes()
        args = cw, self.pid, self.rev, "补充按记录分层的检查。"
        revised = revisions.revise(*args)
        self.assertNotEqual(revised["revision"], self.rev)
        self.assertEqual(revisions.revise(*args)["id"], revised["id"])
        new = self.item(revised["id"])
        self.assertEqual((new["parent"], new["review"], new["phase"]),
                         (self.pid, "PENDING", "REVIEW"))
        self.assertIn(note, new["notes"])
        with self.assertRaises(ValueError):
            self.engine.review(new["id"], self.rev, "approve")
        self.assertEqual(cw.planfile(self.pid).read_bytes(), original)
        self.assertEqual(len(cw.allitems("plans")), 2)
        self.assertEqual(cw.allitems("jobs"), [])

    def execute(self, fail):
        req = self.request(fail)
        self.item()
        self.engine.review(self.pid, self.rev, "approve")
        self.assertEqual(self.item()["phase"], "AUTHORIZATION")
        self.engine.authorize(req)
        queued = cw.jobfile(req["id"]).read_bytes()
        self.engine.authorize(req)
        with self.assertRaises(ValueError):
            self.engine.authorize(dict(req, ram=2))
        self.assertEqual(cw.jobfile(req["id"]).read_bytes(), queued)
        self.assertEqual(len(cw.allitems("jobs")), 1)
        self.assertEqual(cw.load(cw.jobfile(req["id"]))["state"], "QUEUED")
        self.assertEqual(self.item()["phase"], "RUNNING")
        procs = {}
        try:
            cw.dispatch(procs, self.hw)
            self.assertEqual(set(procs), {req["id"]})
            rc = procs[req["id"]].wait(timeout=15)
            self.assertEqual(rc, 9 if fail else 0)
            result = cw.dispatch(procs, self.hw)[0]
        finally:
            for proc in procs.values():
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
        self.assertEqual(result["state"], "FAILED" if fail else "FINISHED")
        wd = cw.D / "runs" / req["id"]
        self.assertTrue((wd / "ran-once").is_file())
        item = self.item()
        expected = "INVESTIGATE" if fail else "COMPLETE"
        self.assertEqual(item["phase"], expected)
        self.assertEqual(len(item["jobs"]), 1)
        outcome = item["jobs"][0]["outcome"]
        self.assertEqual(outcome["status"], expected)
        self.assertTrue(outcome["summary"])
        if fail:
            self.assertTrue(outcome["next_steps"])
        # Re-delivery after a terminal result only returns the original receipt.
        self.assertTrue(dispatch.enqueue(cw, req)["reused"])
        self.assertEqual(self.item()["phase"], expected)
        self.assertEqual(len(cw.allitems("jobs")), 1)
        self.assertEqual(cw.load(cw.jobfile(req["id"]))["state"], result["state"])

    def test_isolate_invalid(self):
        (cw.D/'jobs'/'broken.json').write_text('{')
        self.assertEqual(self.item()['phase'],'REVIEW')
        self.assertTrue(self.engine.sync()['error'])
        with self.assertRaises(ValueError):
            self.engine.review(self.pid,self.rev,'approve')

    def test_missing_review_receipt(self):
        self.item()
        cw.save(cw.planfile(self.pid),dict(self.plan,state='APPROVED'))
        self.assertEqual(self.item()['phase'],'BLOCKED')
        with self.assertRaises(ValueError):
            self.engine.authorize(self.request())

    def test_cpu_success(self):
        self.execute(False)

    def test_cpu_failure_is_not_retried(self):
        self.execute(True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
