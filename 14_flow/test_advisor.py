"""Local HTTP smoke tests, no model or outbound service needed."""
import copy
from http.server import HTTPServer, BaseHTTPRequestHandler
import json
import os
import threading
import unittest
from unittest.mock import patch

import advisor
import roles


def reply(text, **extra):
    msg = dict(role="assistant", content=text, **extra)
    return json.dumps({"choices": [{"message": msg, "finish_reason": "stop"}]}).encode()


class LocalReplies(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append((self.path, self.headers, json.loads(payload)))
        code, data = self.server.responses.pop(0) if self.server.responses else (500, b"")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if code == 307:
            self.send_header("Location", "/wrong")
        self.end_headers()
        self.wfile.write(data)


class AdvisorTest(unittest.TestCase):
    def setUp(self):
        plan = {"body": {"topic": "external", "question": "盲测 /secret/path",
                         "reg_notes": ["secret note"]}}
        hs = roles.hypotheses(plan, {}) + [{"claim": "secret hypothesis"}]
        self.args = [plan, {"feedback": "secret", "notes": ["secret"]}, hs,
                     {"arms": ["secret"]}, {"questions": ["secret"]}]
        params = patch.dict(os.environ, CW_LOCAL_MODEL="fake:1", CW_MODEL_PORT="11434",
                            HTTP_PROXY="http://127.0.0.1:1")
        params.start()
        self.addCleanup(params.stop)

    def server(self, entries):
        s = HTTPServer(("127.0.0.1", 0), LocalReplies)
        s.responses, s.received = entries, []
        self.addCleanup(s.server_close)
        os.environ["CW_MODEL_PORT"] = str(s.server_port)
        t = threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True)
        t.start()
        self.addCleanup(t.join, 2)
        self.addCleanup(s.shutdown)
        return s

    def test_disabled_or_invalid_never_connects(self):
        with patch.object(advisor.http.client, "HTTPConnection") as call:
            os.environ.pop("CW_LOCAL_MODEL")
            self.assertEqual(advisor.advise(*self.args), {})
            os.environ["CW_LOCAL_MODEL"] = "http://secret"
            self.assertIn("error", advisor.advise(*self.args))
            os.environ["CW_LOCAL_MODEL"] = "model"
            os.environ["CW_MODEL_PORT"] = "99999"
            self.assertIn("error", advisor.advise(*self.args))
            call.assert_not_called()

    def test_three_roles_and_isolation(self):
        expected = {"hypothesis": "批次差异可解释结果", "design": "按批次配对", "critique": "检查混杂"}
        s = self.server([(200, reply(json.dumps({k: v}))) for k, v in expected.items()])
        before = copy.deepcopy(self.args)
        self.assertEqual(advisor.advise(*self.args), expected)
        self.assertEqual(self.args, before)
        self.assertEqual(len(s.received), 3)
        for i, (path, headers, body) in enumerate(s.received):
            self.assertEqual(path, "/v1/chat/completions")
            self.assertNotIn("Authorization", headers)
            self.assertNotIn("tools", body)
            self.assertNotIn("secret", str(body))
            context = json.loads(body["messages"][1]["content"])
            self.assertEqual(context["待质疑的建议"], dict(list(expected.items())[:i]))
            self.assertIn("盲测", context["研究摘要"]["研究要素"])

    def test_partial_failure_and_redirect(self):
        s = self.server([(200, reply('{"hypothesis":"新假设"}')), (307, b"")])
        self.assertEqual(set(advisor.advise(*self.args)), {"error"})
        self.assertEqual(len(s.received), 2)

    def test_invalid_replies(self):
        s = self.server([])
        for raw in [b"{}", b"x"*32769, reply('{"hypothesis":"a","state":"APPROVED"}'),
                    reply('{"hypothesis":"a","hypothesis":"b"}'),
                    reply('{"hypothesis":"a"}', tool_calls=[{"id": "id"}]),
                    reply('{"hypothesis":null}'), reply('{"hypothesis":"<script>"}'),
                    reply(json.dumps({"hypothesis": "a"*501}))]:
            s.responses.append((200, raw))
            self.assertEqual(set(advisor.advise(*self.args)), {"error"})


if __name__ == "__main__":
    unittest.main()
