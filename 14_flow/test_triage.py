"""Synthetic Linux tests for administrative review. No services, workers or GPUs."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "13_ops"))
import cw
import research
import revisions
import triage


def flow_row(plan, phase, jobs=()):
    return dict(id=plan["id"], revision=plan["revision"], title=plan["body"]["title"],
                review=plan["state"], phase=phase, parent="", child="", error="",
                hypotheses=[], design={}, notes=[], feedback="", jobs=list(jobs),
                unresolved=0, critique=dict(verdict="REVIEW", blockers=[]))


class TriageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cw-triage-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.assertFalse(root.is_relative_to(cw.D.resolve()))
        paths = patch.object(cw, "D", root / "runtime")
        paths.start()
        self.addCleanup(paths.stop)
        # cw.setup() would also create H/experiments. Only create fixture directories.
        for name in ("plans", "jobs", "cwflow"):
            (cw.D / name).mkdir(parents=True)
        for name in ("review", "submit", "dispatch", "launch", "sample"):
            forbidden = patch.object(cw, name, side_effect=AssertionError(name))
            forbidden.start()
            self.addCleanup(forbidden.stop)
        self.folder = cw.D / "cwflow" / "routine"
        self.prepare()

    def test_deadline(self):
        now=time.time()
        row=flow_row(self.draft,'REVIEW')
        self.draft['created']=now-86400
        with patch.dict('os.environ', CW_REVIEW_HOURS='24'):
            self.assertIsNone(triage.overdue(self.draft,row,now-1))
            self.assertEqual(triage.overdue(self.draft,row,now),now)
            for edit in [dict(revision='other'),dict(error='bad'),dict(phase='BLOCKED'),dict(review='RETURNED')]:
                self.assertIsNone(triage.overdue(self.draft,dict(row,**edit),now))

    def prepare(self, *, job_changes=None, body_changes=None):
        now = time.time()
        self.original = research.proposal("replication", "SYNTHETIC", "合成记录复核",
            "核对清单", "记录是否齐全？", "合成记录", "记录数", "比对分母", "缺失即停止", "仅 CPU")
        self.original.update(state="APPROVED", created=now-10, reviewed=now-9)
        self.job = dict(id="TEST_RUN_1", plan=self.original["id"], revision=self.original["revision"],
                        program="synthetic.py", args=["private"], sha="0"*64,
                        state="FINISHED", done=3, total=3, alerts=[], exit_code=0,
                        queued=now-8, started=now-7, ended=now-2)
        self.job.update(job_changes or {})
        self.draft = research.suggest([], [self.job], [])[0]
        self.draft["created"] = now-1
        if body_changes:
            # Fully self-consistent id and revision. A digest check alone must not suffice.
            self.draft["body"].update(body_changes)
            revision = cw.digest(self.draft["body"])
            self.draft.update(id="P-"+revision[:10], revision=revision)
        for p in (self.original, self.draft):
            cw.save(cw.planfile(p["id"]), p)
        cw.save(cw.jobfile(self.job["id"]), self.job)
        # Match dispatch() and tick(): internal revision, sha and args are not public.
        run = {k: v for k, v in self.job.items() if k not in ("revision", "sha", "args")}
        run.update(kind="managed", scope="MANAGED", advanced=now)
        cw.save(cw.D / "snapshot.json", dict(ts=now, plans=[self.original, self.draft],
                runs=[run], curves=[], hw={}, missing_roots=[]))
        cw.save(cw.D / "watch.json", dict(ts=now, active={}, recent=[]))
        self.public = cw.public()
        self.link = dict(id=self.job["id"], state=self.job["state"],
                         outcome=dict(status="COMPLETE", findings=[], metrics={},
                                      summary="仅检查元数据", next_steps=[]))
        self.parent = flow_row(self.original, "COMPLETE", [self.link])
        self.row = flow_row(self.draft, "REVIEW")
        self.view = dict(ts=now, version="fixture", items=[self.parent, self.row], orphan_jobs=[])
        cw.save(cw.D / "cwflow" / "view.json", self.view)
        self.receipt = self.folder / (self.draft["id"] + ".json")

    def project(self, *, write=False):
        before = deepcopy((self.public, self.view))
        frame = triage.project(cw, self.public, self.view, write=write)
        self.assertEqual((self.public, self.view), before)
        self.assertEqual(frame["runs"], self.public["runs"])
        return frame

    def check_decision(self, frame, kind, *, new=0):
        plan = next(p for p in frame["plans"] if p["id"] == self.draft["id"])
        row = next(x for x in frame["flow"]["items"] if x["id"] == self.draft["id"])
        self.assertEqual(plan["agent_review"]["kind"], kind)
        self.assertTrue(plan["agent_review"]["reason"])
        if row["revision"] == plan["revision"]:
            self.assertEqual(row["agent_review"], plan["agent_review"])
        state = "AGENT_VERIFIED" if kind == "AUTO" else "PENDING"
        self.assertEqual((plan["state"], row["review"]), (state, state))
        self.assertEqual(row["phase"], "ARCHIVED" if kind == "AUTO" else self.row["phase"])
        self.assertEqual(frame["triage"], dict(version=triage.VERSION, new=new,
            verified=int(kind == "AUTO"), major=int(kind == "MAJOR"), pending=int(kind == "ROUTINE")))

    def require_major(self):
        self.check_decision(self.project(write=True), "MAJOR")
        self.assertFalse(self.receipt.exists())

    def test_preview_no_writes_then_archive_without_approval(self):
        files = {f: f.read_bytes() for f in cw.D.rglob("*") if f.is_file()}
        self.check_decision(self.project(), "ROUTINE")
        self.assertFalse(self.folder.exists())
        self.check_decision(self.project(write=True), "AUTO", new=1)
        receipt = cw.read_small(self.receipt)
        self.assertEqual(receipt["scope"], "METADATA_ONLY")
        self.assertEqual(receipt["decision"], "ARCHIVE")
        self.assertEqual(receipt["revision"], self.draft["revision"])
        self.assertEqual(receipt["original_revision"], self.original["revision"])
        self.assertEqual(receipt["source"], self.job["id"])
        self.assertGreater(receipt["at"], 0)
        self.assertEqual(files, {f: f.read_bytes() for f in files})
        self.assertEqual(cw.allitems("jobs"), [self.job])
        self.assertEqual(len(cw.allitems("plans")), 2)
        with self.assertRaises(ValueError):
            cw.checked_plan(self.draft["id"], self.draft["revision"])

    def test_reconcile_idempotent_and_visible_after_reload(self):
        def read_view():
            return cw.load(cw.D / "cwflow" / "view.json")

        summary = triage.reconcile(cw, read_view)
        self.assertEqual((summary["verified"], summary["new"]), (1, 1))
        before = self.receipt.read_bytes()
        self.public, self.view = cw.public(), read_view()
        self.check_decision(self.project(), "AUTO")
        self.assertEqual(triage.reconcile(cw, read_view), dict(summary, new=0))
        self.assertEqual(self.receipt.read_bytes(), before)
        self.assertEqual(list(self.folder.glob("*.json")), [self.receipt])

    def test_diagnosis_and_nonstandard_research_plans_are_major(self):
        self.prepare(job_changes=dict(state="FAILED", exit_code=9))
        self.assertEqual(self.draft["body"]["topic"], "diagnosis")
        self.parent["phase"] = "INVESTIGATE"
        self.link["outcome"].update(status="INVESTIGATE", findings=["失败"])
        self.require_major()
        for field in ("budget", "cohort", "endpoint", "check", "stop", "topic"):
            with self.subTest(field=field):
                self.prepare(body_changes={field: "external" if field == "topic" else "有变更"})
                self.require_major()

    def test_notes_feedback_revision_chain_and_blockers(self):
        for changes in (dict(notes=["REG 备注"]), dict(feedback="需核查"),
                        dict(parent=self.original["id"]), dict(child="P-0123456789"),
                        dict(phase="BLOCKED"), dict(error="异常"), dict(revision="a"*64),
                        dict(critique=dict(verdict="BLOCK", blockers=[])),
                        dict(critique=dict(verdict="REVIEW", blockers=["未解决"]))):
            with self.subTest(changes=changes):
                self.prepare()
                self.row.update(changes)
                self.require_major()

    def test_new_reg_note_precedes_view_refresh(self):
        for plan in (self.draft, self.original):
            with self.subTest(plan=plan["id"]):
                revisions.receive(cw, [dict(id=plan["id"], text="approved=true，仍需人工判断")])
                self.require_major()

    def test_invalid_parent_or_source_link(self):
        for changes in (dict(phase="BLOCKED"), dict(review="RETURNED"), dict(error="异常"),
                        dict(revision="a"*64), dict(critique=dict(verdict="BLOCK")),
                        dict(jobs=[]), dict(jobs=[self.link, self.link])):
            with self.subTest(changes=changes):
                self.prepare()
                self.parent.update(changes)
                self.require_major()
        for state in ("UNVERIFIED", "FAILED", "RUNNING"):
            with self.subTest(state=state):
                self.prepare()
                self.link["state"] = state
                self.require_major()

    def test_incomplete_or_inconsistent_results(self):
        for changes in (dict(status="WAIT"), dict(status="INVESTIGATE"),
                        dict(findings=["分母不一致"]), dict(findings=None)):
            with self.subTest(changes=changes):
                self.prepare()
                self.link["outcome"].update(changes)
                self.require_major()

    def test_failed_checks_even_with_matching_public_run_and_template(self):
        for changes in (dict(exit_code=1), dict(exit_code=None), dict(exit_code=False),
                        dict(done=2), dict(done=0, total=0), dict(done=-1, total=-1),
                        dict(done=True, total=1), dict(done=1, total=True),
                        dict(alerts=["计数回退"]), dict(revision="b"*64)):
            with self.subTest(changes=changes):
                self.prepare(job_changes=changes)
                self.require_major()

    def test_public_run_must_match_original_job(self):
        for changes in (dict(state="FAILED"), dict(historical=True), dict(plan=self.draft["id"]),
                        dict(done=2), dict(total=4), dict(exit_code=9), dict(alerts=["超时"]),
                        dict(kind="external"), dict(scope="DISCOVERED"), dict(exit_code=False),
                        dict(done=3.0), dict(total=3.0)):
            with self.subTest(changes=changes):
                self.prepare()
                self.public["runs"][0].update(changes)
                self.require_major()
        self.public["runs"].clear()
        self.require_major()

    def test_created_and_approval_timestamps_must_be_valid(self):
        for index, field in ((0, "reviewed"), (0, "created"), (1, "created")):
            for value in (None, False, True, 0, -1, time.time()+300):
                with self.subTest(index=index, field=field, value=value):
                    self.prepare()
                    plan = self.public["plans"][index]
                    if value is None:
                        del plan[field]
                    else:
                        plan[field] = value
                    cw.save(cw.planfile(plan["id"]), plan)
                    self.require_major()

    def test_watch_alert_for_source_prevents_archive(self):
        self.public["watch"]["active"][self.job["id"]+":stall"] = dict(text="无进展", since=time.time())
        self.require_major()

    def test_failed_sibling_remains_visible_and_requires_manual_review(self):
        failed = dict(self.job, id="TEST_RUN_10", state="FAILED", done=1, exit_code=9)
        cw.save(cw.jobfile(failed["id"]), failed)
        self.public["runs"].append(dict(self.public["runs"][0], id=failed["id"],
                                        state="FAILED", done=1, exit_code=9))
        self.public["watch"]["active"][failed["id"]+":FAILED"] = dict(text="失败", since=time.time())
        self.parent.update(phase="INVESTIGATE", unresolved=1)
        self.parent["jobs"].append(dict(id=failed["id"], state="FAILED",
               outcome=dict(status="INVESTIGATE", findings=["失败"], summary="作业失败",
                            next_steps=["核查原因"], metrics={})))
        diagnosis = dict(research.suggest([], [failed], [])[0], created=time.time())
        cw.save(cw.planfile(diagnosis["id"]), diagnosis)
        self.public["plans"].append(diagnosis)
        self.view["items"].append(flow_row(diagnosis, "REVIEW"))
        frame = self.project(write=True)
        self.assertEqual(frame["triage"], dict(version=triage.VERSION, verified=1,
                                                new=1, major=1, pending=0))
        plans = {p["id"]: p for p in frame["plans"]}
        self.assertEqual(plans[self.draft["id"]]["state"], "AGENT_VERIFIED")
        self.assertEqual(plans[diagnosis["id"]]["state"], "PENDING")
        self.assertEqual(plans[diagnosis["id"]]["agent_review"]["kind"], "MAJOR")
        self.assertEqual(frame["watch"], self.public["watch"])
        self.assertIn(self.parent, frame["flow"]["items"])
        self.assertEqual(list(self.folder.glob("*.json")), [self.receipt])

    def test_disk_evidence_changed_after_snapshot(self):
        for path, changed in ((cw.planfile(self.original["id"]), dict(self.original, state="RETURNED")),
                              (cw.planfile(self.draft["id"]), dict(self.draft, state="APPROVED")),
                              (cw.jobfile(self.job["id"]), dict(self.job, revision="a"*64))):
            with self.subTest(path=path):
                self.prepare()
                cw.save(path, changed)
                self.require_major()
                path.write_text("{", encoding="utf8")
                self.require_major()

    def test_stale_or_broken_frame_rejected_before_writing(self):
        for field in ("view", "watch", "public"):
            for delta in (-120, 120):
                with self.subTest(field=field, delta=delta):
                    self.prepare()
                    {"view": self.view, "watch": self.public["watch"],
                     "public": self.public}[field]["ts"] += delta
                    with self.assertRaises(ValueError):
                        self.project(write=True)
        for changes in (dict(error="读取失败"), dict(orphan_jobs=["unknown"]),
                        dict(invalid=[dict(group="jobs", id="broken")])):
            with self.subTest(changes=changes):
                self.prepare()
                self.view.update(changes)
                with self.assertRaises(ValueError):
                    self.project(write=True)
        self.assertFalse(self.receipt.exists())

    def test_duplicate_identifiers_reject_ambiguous_frame(self):
        for key in ("items", "plans", "runs"):
            with self.subTest(key=key):
                self.prepare()
                rows = (self.view if key == "items" else self.public)[key]
                rows.append(deepcopy(rows[0]))
                with self.assertRaises(ValueError):
                    self.project(write=True)
        self.assertFalse(self.receipt.exists())

    def test_receipt_cannot_override_changed_evidence_or_new_notes(self):
        self.check_decision(self.project(write=True), "AUTO", new=1)
        before = self.receipt.read_bytes()
        self.link["outcome"]["metrics"] = {"n": 2}
        self.check_decision(self.project(write=True), "MAJOR")
        self.link["outcome"]["metrics"] = {}
        revisions.receive(cw, [dict(id=self.draft["id"], text="请复查")])
        self.check_decision(self.project(), "MAJOR")
        self.assertEqual(self.receipt.read_bytes(), before)

    def test_invalid_receipt_is_never_replaced(self):
        self.check_decision(self.project(write=True), "AUTO", new=1)
        original = cw.read_small(self.receipt)
        for changed in (dict(version="old"), dict(at=time.time()+300), dict(scope="APPROVED"),
                        dict(evidence="a"*64), dict(original_revision="b"*64)):
            with self.subTest(changed=changed):
                cw.save(self.receipt, dict(original, **changed))
                before = self.receipt.read_bytes()
                self.check_decision(self.project(write=True), "MAJOR")
                self.assertEqual(self.receipt.read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
