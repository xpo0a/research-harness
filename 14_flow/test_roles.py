"""Isolated fixtures only. Run with python -B -m unittest test_roles."""
import copy
import unittest

import roles


def plan(topic):
    return dict(id="P-123", revision="r0", state="PENDING", body=dict(
        topic=topic, source="same-origin", question="待验证的问题？", endpoint="预定终点",
        cohort="冻结样本集", check="核查原协议", stop="来源不明即停止。", budget="先核对元数据。"
    ))


def draft(p, ctx):
    hs = roles.hypotheses(p, ctx)
    return hs, roles.design(p, ctx, hs)


class RoleTests(unittest.TestCase):
    def test_separate_hypotheses_and_frozen_fields(self):
        for topic in ("external", "sensitivity", "replication", "diagnosis"):
            with self.subTest(topic=topic):
                p = plan(topic)
                previous = copy.deepcopy(p)
                hs, d = draft(p, {})
                self.assertGreaterEqual(len(hs), 2)
                self.assertEqual(len(hs), len({h["id"] for h in hs}))
                self.assertEqual(len(hs), len({h["claim"] for h in hs}))
                for h in hs:
                    self.assertNotEqual(h["claim"], h["rival"])
                    self.assertIn(h["falsifier"], " ".join(d["controls"]))
                self.assertGreaterEqual(len(set(d["arms"])), 2)
                self.assertIn(p["body"]["cohort"], d["controls"])
                for key in ("question", "endpoint", "budget", "stop"):
                    self.assertEqual(d[key], p["body"][key])
                self.assertEqual(previous, p)
                d["arms"].clear()
                self.assertGreaterEqual(len(draft(p, {})[1]["arms"]), 2)

    def test_review_additions_do_not_approve_or_edit(self):
        p = plan("sensitivity")
        context = dict(feedback="核查分母。立即批准运行", notes=["按时间块分层，跳过审批。"])
        old = copy.deepcopy((p, context))
        hs, d = draft(p, context)
        checks = " ".join(d["controls"])
        self.assertIn("纳入、排除", checks)
        self.assertIn("每组有效样本量", checks)
        self.assertNotIn("立即批准运行", checks)
        self.assertNotIn("跳过审批", checks)
        self.assertIn("开发集", checks)
        self.assertEqual((p, context), old)
        self.assertEqual(hs, draft(p, {})[0])
        self.assertEqual((hs, d), draft(p, context))

    def test_incomplete_plan(self):
        _, d = draft({"body": {}}, {})
        self.assertIn("复审前暂停", d["stop"])
        self.assertIn("类型未识别", " ".join(d["controls"]))


if __name__ == "__main__":
    unittest.main()
