"""Isolated evidence checks. No production paths, processes or GPUs."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from outcomes import analyze


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / "test-001"
        self.folder.mkdir()
        self.job = dict(id=self.folder.name, state="FINISHED", total=3, done=3, exit_code=0,
                        sha="aaa", plan="P-test", revision="xyz", args=["private-args"])
        self.write("request.json", self.job)
        self.write("progress.json", dict(state="FINISHED", done=3, total=3))

    def write(self, name, value):
        (self.folder / name).write_text(json.dumps(value), encoding="utf8")

    def check(self, status, job=None):
        payload = analyze(self.job if job is None else job, self.folder)
        self.assertEqual(payload["status"], status, payload)
        self.assertEqual(set(payload), {"status", "summary", "findings", "next_steps", "metrics"})
        self.assertNotIn("private", json.dumps(payload, allow_nan=False))
        if status == "INVESTIGATE":
            self.assertTrue(payload["findings"] and payload["next_steps"])
            self.assertEqual(payload["metrics"], {})
        return payload

    def test_optional_metrics(self):
        self.assertIn("尚未完成科研验收", self.check("COMPLETE")["summary"])
        self.write("result.json", dict(metrics=dict(loss=0.25, samples=3, auth_token=1111)))
        self.assertEqual(self.check("COMPLETE")["metrics"], dict(loss=0.25, samples=3))
        self.write("result.json", dict(loss=0.25, comment="private", done=3))
        self.assertEqual(self.check("COMPLETE")["metrics"], dict(loss=0.25))
        self.write("progress.json", dict(verified_new=2, reused=1, total_tasks=3))
        self.check("COMPLETE")

    def test_queued_start_and_running(self):
        queued = {"state": "QUEUED", "total": 3, "id": "future"}
        self.assertEqual(analyze(queued, self.base / "future")["status"], "WAIT")
        self.check("INVESTIGATE", dict(queued, id=self.folder.name))
        (self.folder / "progress.json").unlink()
        running = dict(self.job, state="RUNNING", exit_code=None, done=None, started=time.time())
        self.check("WAIT", dict(running, state="STARTING"))
        self.check("WAIT", running)
        self.check("INVESTIGATE", dict(running, started=time.time()-30, timeout=5))
        self.check("INVESTIGATE", dict(running, advanced=time.time()-30, stall=10))
        self.check("INVESTIGATE")

    def test_abnormal_scheduler(self):
        for override in (dict(state="UNKNOWN"), dict(state="UNVERIFIED"), dict(state="BLOCKED"),
                         dict(state="FAILED", exit_code=137), dict(exit_code=None), dict(exit_code=False),
                         dict(alerts=["private alert"]), dict(total=True), dict(done=2), dict(done=3.5),
                         dict(started=120, ended=140, timeout=10)):
            with self.subTest(override=override):
                self.check("INVESTIGATE", dict(self.job, **override))
        (self.folder / "request.json").unlink()
        self.check("INVESTIGATE")

    def test_mismatches(self):
        for changes in (dict(total=4), dict(done=2), dict(done=-1), dict(done=True), dict(done=4),
                        dict(completed=2), dict(checks_passed=False), dict(deviation=True),
                        dict(failed_count=1, difference_count=0), dict(independent_difference_count=2),
                        dict(state="RUNNING"), dict(status="FAILED"), dict(run_id="unrelated")):
            with self.subTest(changes=changes):
                self.write("progress.json", {"total": 3, "done": 3, **changes})
                self.check("INVESTIGATE")
        self.write("progress.json", {"done": 3})
        self.write("request.json", dict(self.job, sha="different"))
        self.check("INVESTIGATE")

    def test_damaged_evidence(self):
        for value in ('{"metrics":{"loss":1e500}}', '{"metrics":{"loss":NaN}}',
                      '{"metrics":{"loss":"private"}}', '{"loss":1,"loss":2}',
                      '{"run_id":"other"}', '[]', '{', ' ' * (1048576 + 1)):
            (self.folder / "result.json").write_text(value, encoding="utf8")
            self.check("INVESTIGATE")
        self.assertEqual(analyze(self.job, self.base / "other")["status"], "INVESTIGATE")
        self.assertEqual(analyze(self.job, self.base / "x" / ".." / self.folder.name)["status"], "INVESTIGATE")

    @unittest.skipUnless(os.name == "posix", "POSIX link and pipe checks")
    def test_unsafe_paths(self):
        outside = self.base / "outside"
        outside.write_text('{"loss":1}', encoding="utf8")
        evidence = self.folder / "result.json"
        evidence.symlink_to(outside)
        self.check("INVESTIGATE")
        evidence.unlink()
        os.mkfifo(evidence)
        self.check("INVESTIGATE")
        link = self.base / "alias"
        link.symlink_to(self.folder)
        self.assertEqual(analyze(dict(self.job, id="alias"), link)["status"], "INVESTIGATE")


if __name__ == "__main__":
    unittest.main()
