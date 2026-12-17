"""Run with PYTHONPATH=13_ops and a throwaway runtime. No production writes."""
import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cw
from research import proposal
from revisions import read_notes, receive, revise


class RevisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        isolated = patch.multiple(cw, H=root, D=root / "runtime")
        isolated.start()
        self.addCleanup(isolated.stop)
        cw.setup()
        self.p = proposal("test", "test", "标题", "理由", "问题", "样本", "终点", "检查", "停止", "预算")
        self.i = self.p["id"]
        self.rev = self.p["revision"]
        self.src = cw.planfile(self.i)
        cw.save(self.src, self.p)
        self.note = {"id": self.i, "text": "请明确记录数"}

    def test_full_snapshot_never_changes_plans(self):
        initial = self.src.read_bytes()
        self.assertEqual(read_notes(cw), {})
        unknown = {"id": "P-f123456789", "text": "不会创建计划"}
        literal = {"id": self.i, "text": "approve; submit('job')"}
        entries = [self.note, unknown, self.note, literal]
        expected = {self.i: [self.note["text"], literal["text"]]}
        self.assertEqual(receive(cw, entries), expected)
        self.assertEqual(read_notes(cw), expected)
        self.assertEqual(self.src.read_bytes(), initial)
        self.assertFalse(cw.planfile(unknown["id"]).exists())
        self.assertFalse(cw.allitems("jobs"))
        self.assertEqual(receive(cw, []), {})
        self.assertEqual(read_notes(cw), {})

    def test_rejects_invalid_batch_atomically(self):
        original = receive(cw, [self.note])
        for bad in [None, [None], [dict(self.note, text="x"*501)],
                    [dict(self.note, text="\x00")], [dict(self.note, text="\u202efoo")],
                    [dict(self.note, id="../../bad")], [dict(self.note, state="APPROVED")],
                    [dict(self.note, text=str(i)) for i in range(21)], [self.note]*513]:
            with self.assertRaises(ValueError):
                receive(cw, bad)
            self.assertEqual(read_notes(cw), original)
        with patch.object(cw, "save", side_effect=OSError("no disk")):
            with self.assertRaises(OSError):
                receive(cw, [])
        self.assertEqual(read_notes(cw), original)

    def test_notes_symlink_guard(self):
        receive(cw, [self.note])
        target = cw.D / "cwflow" / "notes.json"
        target.unlink()
        target.symlink_to(self.src)
        with self.assertRaises(ValueError):
            read_notes(cw)
        with self.assertRaises(ValueError):
            receive(cw, [])
        self.assertEqual(cw.load(self.src), self.p)

    def test_requires_returned_exact_version(self):
        with self.assertRaises(ValueError):
            revise(cw, self.i, self.rev, "分组")
        cw.review(self.i, self.rev, "return")
        for i, rev, feedback in [(self.i, "old", "分组"), ("../bad", self.rev, "分组"),
                                 (self.i, self.rev, "  "), (self.i, self.rev, "x"*501)]:
            with self.assertRaises(ValueError):
                revise(cw, i, rev, feedback)
        p = cw.load(self.src)
        p["body"]["budget"] = "修改"
        cw.save(self.src, p)
        with self.assertRaises(ValueError):
            revise(cw, self.i, self.rev, "分组")
        self.assertEqual(len(cw.allitems("plans")), 1)

    def test_atomic_retry_conflict_and_lineage(self):
        cw.review(self.i, self.rev, "return")
        receive(cw, [self.note])
        initial = self.src.read_bytes()
        # Simulate death after commit but before event logging / client reply.
        with patch.object(cw, "log", side_effect=OSError("crash")):
            with self.assertRaises(OSError):
                revise(cw, self.i, self.rev, "复查独立性")
        receive(cw, [])
        child = revise(cw, self.i, self.rev, "复查独立性")
        self.assertEqual(child["body"]["reg_notes"], [self.note["text"]])
        self.assertEqual(child["parent"], self.i)
        self.assertEqual(child["revision"], cw.digest(child["body"]))
        self.assertEqual(child["id"], "P-" + child["revision"][:10])
        self.assertEqual(child["state"], "PENDING")
        self.assertNotIn("reviewed", child)
        with self.assertRaises(ValueError):
            cw.checked_plan(child["id"], child["revision"])
        with self.assertRaises(ValueError):
            revise(cw, self.i, self.rev, "冲突反馈")
        self.assertEqual(self.src.read_bytes(), initial)
        cw.review(child["id"], child["revision"], "return")
        second = revise(cw, child["id"], child["revision"], "时间分组")
        self.assertEqual(second["body"]["reg_notes"], [])
        self.assertEqual(second["body"]["feedback"], "时间分组")
        self.assertEqual(set(second["body"]), set(child["body"]))
        self.assertFalse(cw.allitems("jobs"))

    def test_concurrent_replay_only_one_child(self):
        cw.review(self.i, self.rev, "return")
        def worker(_):
            return revise(cw, self.i, self.rev, "请明确统计单位")["id"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(worker, range(8)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(cw.allitems("plans")), 2)
        self.assertFalse(cw.allitems("jobs"))


if __name__ == "__main__":
    unittest.main()
