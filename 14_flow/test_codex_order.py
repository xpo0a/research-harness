"""Synthetic in-process operator, model and scheduler. No network, CLI or real jobs."""
import hashlib
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from codex_order import execute


def need(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class CodexOrder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        lock = threading.Lock()
        read = lambda p: json.loads(p.read_bytes())
        self.cw = SimpleNamespace(D=root, need=need, digest=digest, lock=lambda _: lock,
                                  read_small=read, load=read,
                                  save=lambda p, v: p.write_text(json.dumps(v)))
        for name in ("snapshot.json", "watch.json"):
            self.cw.save(root / name, dict(ts=time.time()))
        self.req = dict(id="private_job", plan="P-aaaaaaaaaa", revision="a"*64,
                        program="private.py", sha="b"*64, arguments=["/private/secret", "指令"],
                        cores=4, gpus=0, ram=13, vram=0, total=71, timeout=120, stall=31)
        self.raw = json.dumps(self.req).encode()
        self.plan = dict(id=self.req["plan"], revision=self.req["revision"], state="APPROVED",
                         body=dict(topic="private_topic"))
        self.job = root / "job.json"
        self.path = root / "cwflow/codex_orders/private_job.json"
        self.ask = Mock(return_value=dict(cpu_seconds=480, gpu_seconds=0))
        dispatch = SimpleNamespace(_validate=Mock(side_effect=lambda cw, r: r),
                                   _paths=Mock(return_value=self.job),
                                   _match=Mock(side_effect=lambda cw, e, r:
                                               need(all(r[k] == v for k, v in e.items()), "conflict")))
        self.engine = SimpleNamespace(dispatch=dispatch, scopes=SimpleNamespace(hold=Mock(return_value="")),
                                      validate=Mock(return_value=self.plan),
                                      authorize=Mock(side_effect=self.submit))

    def submit(self, request):
        self.assertFalse(self.job.exists())
        row = dict(request, state="QUEUED")
        row["args"] = row.pop("arguments")
        self.cw.save(self.job, row)
        return dict(id=request["id"], state="QUEUED", reused=False)

    def order(self, raw=None, confirmed=None):
        data = self.raw if raw is None else raw
        return execute(self.cw, self.engine, data,
                       hashlib.sha256(data).hexdigest() if confirmed is None else confirmed,
                       self.ask)

    def test_anonymous_counts_exact_handoff_and_receipt(self):
        req = dict(self.req, gpus=2, vram=10)
        self.ask.return_value["gpu_seconds"] = 240
        result = self.order(json.dumps(req).encode())
        role, prompt, schema = self.ask.call_args.args
        self.assertEqual(role, "codex")
        self.assertEqual(json.loads(prompt[prompt.index("{"):]), dict(cores=4, gpus=2, timeout=120))
        self.assertNotIn("private", prompt + str(schema))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), {"cpu_seconds", "gpu_seconds"})
        self.engine.authorize.assert_called_once_with(req)
        record = self.cw.read_small(self.path)
        self.assertEqual(record["queue"], result)
        self.assertEqual(record["budget"], self.ask.return_value)
        self.assertNotIn("secret", self.path.read_text())

    def test_confirmation_and_unique_fields_before_model(self):
        with self.assertRaises(ValueError):
            self.order(self.raw + b" ", hashlib.sha256(self.raw).hexdigest())
        for raw in (b" " * 65537, b'{"cores":4,' + self.raw[1:]):
            with self.assertRaises(ValueError):
                self.order(raw)
        self.engine.dispatch._validate.side_effect = ValueError("invalid")
        with self.assertRaises(ValueError):
            self.order()
        self.ask.assert_not_called()
        self.engine.authorize.assert_not_called()

    def test_review_scope_and_heartbeat_before_model(self):
        for change in (dict(state="PENDING"), dict(revision="b"*64), dict(body={"topic":"external"}),
                       dict(body={"topic":"restricted"})):
            self.engine.validate.return_value = dict(self.plan, **change)
            with self.assertRaises(ValueError):
                self.order()
        self.engine.validate.return_value = self.plan
        self.engine.scopes.hold.return_value = "hold"
        with self.assertRaises(ValueError):
            self.order()
        self.engine.scopes.hold.return_value = ""
        for delta in (-35, 60):
            self.cw.save(self.cw.D / "watch.json", dict(ts=time.time() + delta))
            with self.assertRaises(ValueError):
                self.order()
        self.ask.assert_not_called()
        self.engine.authorize.assert_not_called()

    def test_wrong_or_injected_model_output_never_queues(self):
        good = self.ask.return_value
        for reply in ([], {}, dict(good, cpu_seconds=479), dict(good, gpu_seconds=False),
                      dict(good, cpu_seconds=480.0), dict(good, command="replace")):
            self.ask.return_value = reply
            with self.assertRaises(ValueError):
                self.order()
        self.ask.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.order()
        self.assertFalse(self.path.exists())
        self.engine.authorize.assert_not_called()

    def test_stale_heartbeat_during_inference(self):
        def expire(*_):
            self.cw.save(self.cw.D / "snapshot.json", dict(ts=0))
            return self.ask.return_value
        self.ask.side_effect = expire
        with self.assertRaises(ValueError):
            self.order()
        self.engine.authorize.assert_not_called()

    def test_approval_withdrawn_during_inference(self):
        self.engine.validate.side_effect = [self.plan, dict(self.plan, state="RETURNED")]
        with self.assertRaises(ValueError):
            self.order()
        self.ask.assert_called_once()
        self.engine.authorize.assert_not_called()

    def test_concurrent_replay_and_conflicts(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.order(), range(3)))
        self.assertEqual(sum(not r["reused"] for r in results), 1)
        self.cw.save(self.job, dict(self.cw.load(self.job), state="FAILED"))
        self.assertEqual(self.order()["state"], "FAILED")
        with self.assertRaises(ValueError):
            self.order(self.raw + b" ")
        self.cw.save(self.job, dict(self.cw.load(self.job), ram=19))
        with self.assertRaises(ValueError):
            self.order()
        self.job.unlink()
        with self.assertRaises(ValueError):
            self.order()
        self.ask.assert_called_once()
        self.engine.authorize.assert_called_once_with(self.req)

    def test_crash_after_enqueue_reconciles_without_resubmitting(self):
        def crash(request):
            self.submit(request)
            raise InterruptedError
        self.engine.authorize.side_effect = crash
        with self.assertRaises(InterruptedError):
            self.order()
        self.assertIsNone(self.cw.load(self.path)["queue"])
        self.assertTrue(self.order()["reused"])
        self.assertTrue(self.cw.load(self.path)["queue"]["reused"])
        self.cw.save(self.path, dict(self.cw.load(self.path), budget={}))
        with self.assertRaises(ValueError):
            self.order()
        self.ask.assert_called_once()
        self.engine.authorize.assert_called_once()


if __name__ == "__main__":
    unittest.main()
