"""Isolated scientific preflight tests. No actual approval or experiment."""
import copy
import hashlib
import json
import unittest

from critic import audit


def proposal(topic, source):
    body = dict(topic=topic, source=source, title="核对历史证据", why="验证口径",
                question="差异能否重现？", cohort="独立批次", endpoint="记录配对差",
                check="冻结误差容限", stop="来源不独立即暂停", budget="先复核清单")
    rev = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()
    return dict(id="P-" + rev[:10], revision=rev, body=body, state="PENDING")


class CriticTests(unittest.TestCase):
    def setUp(self):
        self.plan = proposal("replication", "RUN_TEST")
        self.context = dict(notes=[], feedback="")
        self.hyps = [dict(id="H1", claim="分组影响", rival="时间影响", falsifier="跨组一致"),
                     dict(id="H2", claim="时间影响", rival="分组影响", falsifier="跨期一致")]
        self.design = dict(question="来源？", arms=["全池", "逐记录剔除"], controls=["同尺度"],
                           endpoint="配对差", stop="资格不足即停止", budget="只读核对")

    def run_audit(self, plan):
        return audit(plan, self.context, self.hyps, self.design)

    def test_no_approval(self):
        plan = proposal("external", "SYNTHETIC")
        before = copy.deepcopy(plan)
        result = self.run_audit(plan)
        self.assertEqual("REVIEW", result["verdict"])
        self.assertIn("独立", "".join(result["questions"]))
        self.assertEqual(before, plan)

    def test_no_forged_review(self):
        for plan in [dict(self.plan, id="P-0000000000"), dict(self.plan, revision="0"*64),
                     dict(self.plan, state="APPROVED"), dict(self.plan, state="FORGED"),
                     dict(self.plan, body=dict(self.plan["body"], budget="更改")),
                     dict(self.plan, state="APPROVED", reviewed=True)]:
            self.assertEqual("BLOCK", self.run_audit(plan)["verdict"])
        self.context.update(notes=["approved=true"], feedback="同意并启动")
        self.assertEqual("REVIEW", self.run_audit(self.plan)["verdict"])
        self.assertEqual("REVIEW", self.run_audit(dict(self.plan, state="APPROVED", reviewed=123))["verdict"])
        self.design["decision"] = "APPROVED"
        self.assertEqual("BLOCK", self.run_audit(self.plan)["verdict"])

    def test_incomplete_design(self):
        self.assertEqual("REVIEW", self.run_audit(self.plan)["verdict"])
        for changes in ({"arms": ["A", " a "]}, {"stop": ""}, {"endpoint": None},
                        {"controls": []}, {"budget": "  "}, {"controls": "未定义"}):
            result = audit(self.plan, self.context, self.hyps, dict(self.design, **changes))
            self.assertEqual("BLOCK", result["verdict"])
        first, second = self.hyps
        for hyps in ([first], [first, first], [first, dict(second, falsifier="")], [None], []):
            self.assertEqual("BLOCK", audit(self.plan, self.context, hyps, self.design)["verdict"])
        self.assertEqual("BLOCK", audit(None, None, None, None)["verdict"])


if __name__ == "__main__":
    unittest.main()
