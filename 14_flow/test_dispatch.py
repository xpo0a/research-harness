"""Synthetic queue tests. No controller, launcher, real plan or hardware is used."""
import hashlib
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import cw
from dispatch import enqueue
from research import proposal


class TestHandoff(unittest.TestCase):
    def setUp(self):
        active = patch.dict("os.environ", CW_ENABLE_EXECUTION="1")
        active.start()
        self.addCleanup(active.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.hw = {"limit": 8, "gpus": [{"uuid": "synthetic"}]}
        isolated = patch.multiple(cw, H=root, D=root / "runtime", O=root / "13_ops",
                                  sample=lambda _: self.hw)
        isolated.start()
        self.addCleanup(isolated.stop)
        cw.setup()
        self.src = cw.O / "programs" / "synthetic.py"
        self.src.parent.mkdir(parents=True, exist_ok=True)
        self.src.write_bytes(b"raise RuntimeError('not to be executed')\n")
        self.plan = proposal("test", "dummy", "test", "a", "b", "c", "d", "e", "f", "g")
        cw.save(cw.planfile(self.plan["id"]), self.plan)
        self.req = dict(id="flow_case", plan=self.plan["id"], revision=self.plan["revision"],
                        program=self.src.name, sha=hashlib.sha256(self.src.read_bytes()).hexdigest(),
                        cores=0, gpus=1, ram=4, vram=2, total=100, timeout=120, stall=30,
                        arguments=["--size", "100"])

    def approve(self):
        cw.review(self.req["plan"], self.req["revision"], "approve")

    def test_oversized(self):
        self.approve()
        with self.assertRaises(ValueError):
            enqueue(cw,dict(self.req,arguments=['文'*30000]))
        self.assertFalse(cw.allitems("jobs"))

    def test_no_implicit_permission(self):
        with self.assertRaises(ValueError):
            enqueue(cw, self.req)
        cw.review(self.req["plan"], self.req["revision"], "return")
        with self.assertRaises(ValueError):
            enqueue(cw, self.req)
        self.assertFalse(cw.allitems("jobs"))

    def test_changed_body_and_wrong_plan(self):
        self.approve()
        file = cw.planfile(self.req["plan"])
        original = cw.load(file)
        for change in ({"body": {"title": "new"}}, {"id": "different"}):
            cw.save(file, dict(original, **change))
            with self.assertRaises(ValueError):
                enqueue(cw, self.req)
        self.assertFalse(cw.allitems("jobs"))

    def test_input_rejections(self):
        self.approve()
        bad = [dict(self.req, **{k: value}) for k, value in [
            ("revision", "a" * 64), ("id", "../bad"), ("program", "../synthetic.py"),
            ("program", "other.sh"), ("sha", "a" * 64), ("sha", None), ("ram", 0),
            ("cores", 8), ("cores", False), ("gpus", 2), ("gpus", -1), ("vram", 0),
            ("total", 3.2), ("timeout", 29), ("stall", 14), ("arguments", "--bad"),
            ("arguments", ["bad\0"]), ("arguments", [1]), ("extra", "invalid")]]
        bad.append({k: v for k, v in self.req.items() if k != "sha"})
        for req in bad:
            with self.subTest(req=req), self.assertRaises(ValueError):
                enqueue(cw, req)
        self.assertFalse(cw.allitems("jobs"))

    def test_symlink_and_orphan_directory(self):
        self.approve()
        alias = self.src.parent / "alias.py"
        alias.symlink_to(self.src)
        with self.assertRaises(ValueError):
            enqueue(cw, dict(self.req, program=alias.name))
        (cw.D / "runs" / self.req["id"]).mkdir()
        with self.assertRaises(ValueError):
            enqueue(cw, self.req)
        self.assertFalse(cw.allitems("jobs"))

    def test_entrypoint_mutates_during_native_submission(self):
        self.approve()
        def replace_before_hash(_):
            self.src.write_bytes(b"raise RuntimeError('changed')\n")
            return self.hw
        original_save = cw.save
        with patch.object(cw, "sample", replace_before_hash), self.assertRaises(ValueError):
            enqueue(cw, self.req)
        self.assertIs(cw.save, original_save)
        self.assertFalse(cw.allitems("jobs"))

    def test_crash_after_persist(self):
        self.approve()
        with patch.object(cw, "log", side_effect=InterruptedError("after save")):
            with self.assertRaises(InterruptedError):
                enqueue(cw, self.req)
        file = cw.jobfile(self.req["id"])
        before = file.read_bytes()
        with patch.object(cw, "sample", side_effect=AssertionError("re-submitted")):
            result = enqueue(cw, self.req)
        self.assertEqual(result, {"id": self.req["id"], "state": "QUEUED", "reused": True})
        self.assertEqual(before, file.read_bytes())
        self.assertEqual(len(cw.allitems("jobs")), 1)

    def test_failure_is_never_resubmitted_and_conflicts_are_rejected(self):
        self.approve()
        self.assertFalse(enqueue(cw, self.req)["reused"])
        file = cw.jobfile(self.req["id"])
        cw.save(file, dict(cw.load(file), state="FAILED", exit_code=1))
        self.assertEqual(enqueue(cw, self.req), {"id": self.req["id"], "state": "FAILED",
                                                "reused": True})
        for key, different in [("cores", 1), ("ram", 8), ("vram", 4), ("total", 50),
                               ("gpus", 0), ("timeout", 121), ("stall", 31),
                               ("arguments", ["100", "--size"]), ("sha", "f" * 64),
                               ("program", "different.py")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                enqueue(cw, dict(self.req, **{key: different}))
        self.assertEqual(cw.load(file)["state"], "FAILED")

    def test_concurrent_replay(self):
        self.approve()
        ready = Barrier(4, timeout=10)
        def caller(_):
            ready.wait()
            return enqueue(cw, self.req)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(caller, range(4)))
        self.assertEqual(sum(not r["reused"] for r in results), 1)
        self.assertEqual(len(cw.allitems("jobs")), 1)
        self.assertEqual((cw.D / "events.jsonl").read_text().count('"event": "queued"'), 1)
        self.assertEqual(len(list((cw.D / "runs").iterdir())), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
