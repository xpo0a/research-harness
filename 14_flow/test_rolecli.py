"""Offline transport tests. No real CLI or process group is invoked."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import rolecli


class TransportTests(unittest.TestCase):
    schema = {"type": "object", "properties": {"label": {"type": "string"}}}
    prompt = '评议 $(touch forbidden) ; & " --mode dangerous'

    def setUp(self):
        temp = tempfile.TemporaryDirectory
        self.folders = []

        def folder(*, dir, prefix):
            self.assertEqual(dir, "/tmp")
            context = temp(prefix=prefix)
            self.folders.append(Path(context.name))
            return context

        def start(mock_patch):
            self.addCleanup(mock_patch.stop)
            return mock_patch.start()

        start(patch.dict(os.environ, CW_ENABLE_AGENTS="1"))
        start(patch.object(tempfile, "TemporaryDirectory", side_effect=folder))
        self.popen = start(patch.object(subprocess, "Popen", side_effect=self.launch))
        self.kill = start(patch.object(os, "killpg", create=True))
        if os.name == "nt":
            start(patch.object(os, "O_NOFOLLOW", 0, create=True))
            start(patch.object(os, "O_NONBLOCK", 0, create=True))
            start(patch.object(rolecli.signal, "SIGKILL", 9, create=True))
        self.proc = Mock(pid=23456)
        self.proc.wait.return_value = 0
        self.answer = b'{"label":"$(never execute)"}'

    def test_structured_envelope_required(self):
        for self.answer in (b'{"response":"OK"}', b'{"status":"failed","structured_output":{}}',
                            b'{"structured_output":"{}"}', b'{"structured_output":{"a":0,"a":1}}'):
            with self.assertRaises(rolecli.RoleCLIError):
                rolecli.ask("agy", self.prompt, self.schema)

    def launch(self, argv, **kw):
        if "-o" in argv:
            self.assertEqual(Path(argv[argv.index("-o") + 1]).parent, kw["cwd"])
            Path(argv[argv.index("-o") + 1]).write_bytes(self.answer)
            schema = Path(argv[argv.index("--output-schema") + 1])
            self.assertEqual(schema.parent, kw["cwd"])
            self.assertEqual(json.loads(schema.read_text(encoding="utf-8")), self.schema)
        else:
            kw["stdout"].write(self.answer)
            kw["stdout"].flush()
        return self.proc

    def tearDown(self):
        self.assertTrue(all(not path.exists() for path in self.folders))

    def test_argv_isolation_and_new_directory(self):
        for role in ("agy", "codex"):
            self.answer = (b'{"structured_output":{"label":"$(never execute)"}}'
                           if role=="agy" else b'{"label":"$(never execute)"}')
            with patch.dict(os.environ, {"SECRET": "sensitive", "PATH": "untrusted"}):
                result = rolecli.ask(role, self.prompt, self.schema)
            self.assertEqual(result, {"label": "$(never execute)"})
            argv, = self.popen.call_args.args
            kw = self.popen.call_args.kwargs
            self.assertEqual(kw["cwd"], self.folders[-1])
            self.assertEqual(argv[-1], self.prompt)
            self.assertFalse(kw["shell"])
            self.assertTrue(kw["start_new_session"])
            self.assertEqual(kw["stdin"], subprocess.DEVNULL)
            self.assertEqual(kw["stderr"], subprocess.DEVNULL)
            env = kw["env"]
            self.assertNotIn("SECRET", env)
            self.assertNotIn("untrusted", env["PATH"])
            self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "")
            self.assertEqual(env["GIT_CEILING_DIRECTORIES"], "/tmp")
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
                self.assertNotIn(key, env)
            if role == "agy":
                self.assertEqual(argv[:4], ["agy", "--mode", "plan", "--sandbox"])
                self.assertNotIn("--disable-slash-commands", argv)
                self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), self.schema)
            else:
                self.assertEqual(argv[0], "codex")
                self.assertEqual(env["CODEX_HOME"], str(Path.home() / ".codex"))
                self.assertEqual(argv[argv.index("-s") + 1], "read-only")
                self.assertEqual([argv[i+1] for i, a in enumerate(argv) if a == "--disable"],
                                 ["shell_tool", "multi_agent"])
        self.assertEqual(len(set(self.folders)), 2)
        self.kill.assert_not_called()

    def test_reject_bad_inputs_before_launch(self):
        for role in ("other", "AGY", "../agy", ["agy"], None):
            with self.assertRaises(rolecli.RoleCLIError):
                rolecli.ask(role, self.prompt, self.schema)
        for prompt in ("", " --help", "\n/run", "\x00", "字" * 23000):
            with self.assertRaises(rolecli.RoleCLIError):
                rolecli.ask("agy", prompt, self.schema)
        self.popen.assert_not_called()

    def test_strict_output(self):
        for self.answer in (b'{"a":{"b":1,"b":2}}', b'{}{}', b'[]', b'{"v":NaN}',
                            b'{"n":1e400}', b'{"s":"\\ud800"}', b'\xff', b' ' * 65537):
            with self.subTest(answer=self.answer[:32]), self.assertRaises(rolecli.RoleCLIError):
                rolecli.ask("codex", self.prompt, self.schema)

    def test_deadline_kills_and_reaps_group(self):
        self.proc.wait.side_effect = [subprocess.TimeoutExpired(self.prompt, 0.25), -9]
        with patch.object(rolecli, "time") as clock:
            clock.monotonic.side_effect = [0, 0, 145]
            with self.assertRaisesRegex(rolecli.RoleCLIError, "^timeout$") as exc:
                rolecli.ask("agy", self.prompt, self.schema)
        self.assertIsNone(exc.exception.__context__)
        self.kill.assert_called_once_with(self.proc.pid, 9)
        self.assertEqual(self.proc.wait.call_count, 2)

    def test_oversize_during_execution(self):
        self.answer = b"x" * 65537
        self.proc.wait.side_effect = [subprocess.TimeoutExpired(self.prompt, 0.25), -9]
        with self.assertRaisesRegex(rolecli.RoleCLIError, "^output_too_large$"):
            rolecli.ask("agy", self.prompt, self.schema)
        self.kill.assert_called_once_with(self.proc.pid, 9)

    def test_sanitized_failures(self):
        self.proc.wait.return_value = 1
        with self.assertRaisesRegex(rolecli.RoleCLIError, "^cli_failed$"):
            rolecli.ask("agy", self.prompt, self.schema)
        self.popen.side_effect = OSError(self.prompt)
        with self.assertRaisesRegex(rolecli.RoleCLIError, "^cli_io$") as exc:
            rolecli.ask("agy", self.prompt, self.schema)
        self.assertIsNone(exc.exception.__context__)


if __name__ == "__main__":
    unittest.main()
