"""Offline tests. Loopback ephemeral HTTP, mocked REG and SSH, actual local Python pipe."""
import contextlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import bridge as b

REV = "f" * 64
ID = "P-" + REV[:10]
REQUEST = {"id": ID, "revision": REV, "decision": "approve"}
TRIAGE = {"scope": "routine"}
COUNTS = {"ok": True, "verified": 7, "major": 2, "new": 3, "pending": 1}


def frame(state="PENDING", phase="REVIEW", kind="MAJOR"):
    return dict(ts=10000, remote_clock=10001, watch={"ts": 9999, "active": {}},
                triage={"version": "v1"},
                plans=[dict(id=ID, revision=REV, state=state, agent_review={"kind": kind})], runs=[],
                flow=dict(ts=9999, items=[dict(id=ID, revision=REV, review=state,
                                               phase=phase, critique={"verdict": "REVIEW"})]))


class TestCW(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(b, "DIR", Path(tmp)))
        stack.enter_context(patch.object(b, "PID_FILE", Path(tmp) / "bridge.pid"))
        # Fail closed even if a test forgets to stub a remote or REG operation.
        stack.enter_context(patch.object(b, "SSH", ["NO_REMOTE_IN_TESTS"]))
        b.install_frame(b.encode(frame()))

    def test_config(self):
        valid = {"CW_SSH_HOST": "my-server", "CW_REMOTE_ROOT": "/srv/work with spaces"}
        ssh, cmd = b.remote_config(valid)
        self.assertEqual(ssh[-1], "my-server")
        self.assertIn("cd '/srv/work with spaces' &&", cmd)
        for bad in ({}, dict(valid, CW_SSH_HOST="-oProxyCommand=bad"), dict(valid, CW_REMOTE_ROOT="rel")):
            with self.assertRaises(ValueError):
                b.remote_config(bad)

    def test_large_pipe(self):
        body = frame()
        body["flow"]["items"][0]["notes"] = ["回" * 800000]
        # A real child, no network or production data.
        raw = b.run_json([sys.executable, "-B", "-c",
                          "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read())"], body)
        self.assertGreater(len(raw), 2 * 1024 * 1024)
        b.install_frame(raw)
        self.assertEqual(b.snapshot()["flow"], body["flow"])

    def test_clock_and_degradation(self):
        x = b.snapshot()
        self.assertTrue(b.fresh(x, True))
        x["flow"]["ts"] -= 100
        self.assertFalse(b.fresh(x, True))
        del x["flow"]
        self.assertTrue(b.fresh(x))
        with self.assertRaises(RuntimeError):
            b.validate("review", REQUEST, x)
        x["watch"]["ts"] -= 40
        self.assertFalse(b.fresh(x))
        x = b.snapshot()
        x["bridge"]["connected"] = False
        self.assertFalse(b.fresh(x))

    def test_triage_body_and_freshness(self):
        x = b.snapshot()
        self.assertEqual(b.validate("triage", TRIAGE, x), TRIAGE)
        for bad in (None, [], "routine", {}, {"scope": "all"}, {"scope": "MAJOR"},
                    {"scope": True}, dict(TRIAGE, id=ID), dict(TRIAGE, decision="approve")):
            with self.subTest(body=bad), self.assertRaises(ValueError):
                b.validate("triage", bad, x)
        for section, key, val in (("watch", "ts", 9966), ("flow", "ts", 9911),
                                  ("flow", "items", []), ("flow", "error", "stale"),
                                  ("bridge", "connected", False)):
            x = {**b.snapshot(), section: {**b.snapshot()[section], key: val}}
            with self.subTest(section=section, key=key), self.assertRaises(RuntimeError):
                b.validate("triage", TRIAGE, x)

    def test_missing_triage_fails_closed(self):
        for triage in (None, [], {}, {"version": ""}, {"version": "  "}, {"version": True},
                       {"version": "v1", "error": "unavailable"}):
            x = b.snapshot()
            if triage is None:
                del x["triage"]
            else:
                x["triage"] = triage
            for op, req in (("triage", TRIAGE), ("review", REQUEST),
                            ("review", dict(REQUEST, decision="return"))):
                with self.subTest(op=op, triage=triage), self.assertRaises(RuntimeError):
                    b.validate(op, req, x)

    def test_only_major_pending_can_be_reviewed(self):
        for meta in (None, [], {}, {"kind": "ROUTINE"}, {"kind": "AGENT_VERIFIED"},
                     {"kind": "major"}, {"kind": "UNKNOWN"}):
            x = frame()
            if meta is None:
                del x["plans"][0]["agent_review"]
            else:
                x["plans"][0]["agent_review"] = meta
            b.install_frame(b.encode(x))
            for decision in ("approve", "return"):
                with self.subTest(meta=meta, decision=decision), self.assertRaises(RuntimeError):
                    b.validate("review", dict(REQUEST, decision=decision), b.snapshot())
        for plan, item in (("PENDING", "AGENT_VERIFIED"), ("AGENT_VERIFIED", "PENDING"),
                           ("AGENT_VERIFIED", "AGENT_VERIFIED")):
            x = frame(plan, "ARCHIVED")
            x["flow"]["items"][0]["review"] = item
            b.install_frame(b.encode(x))
            for decision in ("approve", "return"):
                with self.subTest(plan=plan, item=item, decision=decision), self.assertRaises(RuntimeError):
                    b.validate("review", dict(REQUEST, decision=decision), b.snapshot())

    def test_triage_response(self):
        with patch.object(b, "run_json") as child:
            child.return_value = b.encode(dict(COUNTS, private="do not expose"))
            self.assertEqual(b.remote("triage", TRIAGE), COUNTS)
            child.assert_called_once_with(b.SSH + [b.CMD + "triage"], TRIAGE, timeout=45)
            child.return_value = b.encode(dict(COUNTS, new=0))
            self.assertEqual(b.remote("triage", TRIAGE)["new"], 0)
            for field in COUNTS:
                bad = [{k: v for k, v in COUNTS.items() if k != field}]
                bad.extend({**COUNTS, field: v} for v in
                           ((False, 1, "ok") if field == "ok" else (True, -1, 2**53, 2.5, "1", None)))
                for obj in bad:
                    child.return_value = b.encode(obj)
                    with self.subTest(reply=obj), self.assertRaises(ValueError):
                        b.remote("triage", TRIAGE)
            for raw in (b"null", b"{}", b"[]", b.encode(dict(COUNTS, new=8)),
                        b'{"ok":false,' + b.encode(COUNTS)[1:]):
                child.return_value = raw
                with self.assertRaises(ValueError):
                    b.remote("triage", TRIAGE)

    def test_replay_and_review_gate(self):
        x = b.snapshot()
        self.assertEqual(b.validate("review", REQUEST, x), REQUEST)
        f = x["flow"]["items"][0]
        f["critique"]["verdict"] = "BLOCK"
        with self.assertRaises(RuntimeError):
            b.validate("review", REQUEST, x)
        self.assertEqual(b.validate("review", dict(REQUEST, decision="return"), x)["decision"], "return")
        f["revision"] = "0" * 64
        with self.assertRaises(RuntimeError):
            b.validate("review", dict(REQUEST, decision="return"), x)
        f["revision"] = REV
        for req in [dict(REQUEST, program="x"), dict(REQUEST, decision="submit"), dict(REQUEST, id="any")]:
            with self.assertRaises(ValueError):
                b.validate("review", req, x)

    def test_revision(self):
        b.install_frame(b.encode(frame("RETURNED", "RETURNED")))
        body = {"id": ID, "revision": REV, "feedback": "修改" * 250}
        x = b.snapshot()
        self.assertEqual(b.validate("revise", body, x), body)
        for text in ["   ", "改" * 501]:
            with self.assertRaises(ValueError):
                b.validate("revise", dict(body, feedback=text), x)
        x["flow"]["items"][0]["child"] = ID
        with self.assertRaises(RuntimeError):
            b.validate("revise", body, x)

    def test_reg_updates_and_dedup(self):
        actions = []
        notes = [{"id": ID, "text": "请检查"}]

        def child(args, obj, **kw):
            if args[:1] == ["node"]:
                name = Path(args[-1]).name
                actions.append(name)
                if name == "knowledge.cjs":
                    return b.encode({"node": "n", "notes": notes})
                self.assertNotIn("flow", obj)
                return b""
            actions.append(args[-1].split()[-1])
            self.assertEqual(obj, {"notes": notes})
            return b'{"ok":true}'

        with patch.object(b, "run_json", side_effect=child):
            mgr = b.RegSync()
            mgr.once()
            mgr.once()
            self.assertEqual(actions, ["sync.cjs", "knowledge.cjs", "notes", "knowledge.cjs"])
            notes[0]["text"] = "修改意见"
            mgr.once()
            self.assertEqual(actions[-2:], ["knowledge.cjs", "notes"])
            mgr.last_notes -= 310
            mgr.once()
            self.assertEqual(actions[-2:], ["knowledge.cjs", "notes"])
            notes[0]["extra"] = "unexpected field"
            with patch("builtins.print") as log:
                mgr.once()
                log.assert_called_once()
            self.assertEqual(actions[-1], "knowledge.cjs")
            self.assertTrue(b.snapshot()["bridge"]["regok"])
            self.assertFalse(b.snapshot()["bridge"]["knowledgeok"])

    def test_http(self):
        with b.http.ThreadingHTTPServer(("127.0.0.1", 0), b.App) as server:
            port = server.server_port
            origin = f"http://127.0.0.1:{port}"
            threading.Thread(target=server.serve_forever, daemon=True).start()
            headers = {"Content-Type": "application/json", "Origin": origin, "X-CW": b.TOKEN}

            def call(path, head, raw=b.encode(REQUEST), expected=None):
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as c:
                    c.request("POST", path, raw, head)
                    resp = c.getresponse()
                    data = json.loads(resp.read())
                    if expected is not None:
                        self.assertEqual(data, expected)
                    self.assertNotIn("private", str(data))
                    return resp.status

            try:
                with patch.object(b, "BASE", origin), patch.object(b, "run_json", return_value=b.encode({"id": ID, "ok": True})) as child:
                    for key in ("Origin", "Host", "X-CW"):
                        self.assertEqual(call("/review", {**headers, key: "bad"}), 403)
                        self.assertEqual(call("/triage", {**headers, key: "bad"}, b.encode(TRIAGE)), 403)
                    self.assertEqual(call("/submit", headers), 403)
                    self.assertEqual(call("/triage?scope=all", headers, b.encode(TRIAGE)), 403)
                    self.assertEqual(call("/triage", headers), 400)
                    self.assertEqual(call("/triage", headers, b'{"scope":"all","scope":"routine"}'), 400)
                    b.install_frame(b.encode(frame(kind="ROUTINE")))
                    self.assertEqual(call("/review", headers), 409)
                    self.assertEqual(call("/review", headers, b.encode(dict(REQUEST, decision="return"))), 409)
                    child.assert_not_called()
                    child.return_value = b.encode(dict(COUNTS, private="hidden"))
                    self.assertEqual(call("/triage", headers, b.encode(TRIAGE), COUNTS), 200)
                    child.assert_called_once_with(b.SSH + [b.CMD + "triage"], TRIAGE, timeout=45)
                    child.return_value = b.encode({"ok": True, "private": "hidden"})
                    self.assertEqual(call("/triage", headers, b.encode(TRIAGE)), 409)
                    b.install_frame(b.encode(frame()))
                    child.return_value = b.encode({"id": ID, "ok": True})
                    self.assertEqual(call("/review", headers), 200)
                    self.assertEqual(child.call_args.args, (b.SSH + [b.CMD + "review"], REQUEST))
                    child.side_effect = subprocess.TimeoutExpired("ssh", 1)
                    self.assertEqual(call("/review", headers), 409)
                    self.assertEqual(call("/triage", headers, b.encode(TRIAGE)), 409)
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
