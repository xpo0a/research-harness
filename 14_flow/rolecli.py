"""Linux noninteractive transport. The caller whitelists tasks and validates replies.

Only anonymous prompts belong here. A returned dict is untrusted data and must
never be evaluated or forwarded as instructions.
"""
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import time


_HOME = Path.home()
_AGENT_PATH = os.getenv("CW_AGENT_PATH", f"{_HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin")
_LIMIT = 65536
_TIMEOUT = 145


class RoleCLIError(RuntimeError):
    """Static failure code, safe to report without exposing arguments or output."""


def _environment(role, cwd):
    # Never inherit secrets, shell startup hooks, parent paths or proxy overrides.
    env = {
        "HOME": str(_HOME), "USER": _HOME.name, "LANG": "C.UTF-8", "TERM": "dumb",
        "PATH": _AGENT_PATH,
        "TMPDIR": str(cwd), "GIT_CEILING_DIRECTORIES": "/tmp",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM": "0",
        "CUDA_VISIBLE_DEVICES": "", "NVIDIA_VISIBLE_DEVICES": "void",
    }
    if role == "codex":
        env["CODEX_HOME"] = str(_HOME / ".codex")
    return env


def _command(role, prompt, schema_text, cwd, reply):
    if role == "agy":
        return [
            "agy", "--mode", "plan", "--sandbox",
            "--print-timeout", "115s", "--output-format", "json",
            "--json-schema", schema_text, "--print", prompt,
        ]
    schema_file = cwd / "schema.json"
    schema_file.write_text(schema_text, encoding="utf-8")
    return [
        "codex", "exec", "--ignore-user-config", "--ephemeral",
        "-s", "read-only", "--skip-git-repo-check", "--color", "never",
         "-c", 'model_reasoning_effort="low"',
        "--disable", "shell_tool", "--disable", "multi_agent",
        "--output-schema", str(schema_file), "-o", str(reply), prompt,
    ]


def _check_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise RoleCLIError("unsafe_output")
    if info.st_size > _LIMIT:
        raise RoleCLIError("output_too_large")


def _run(role, command, cwd, reply):
    deadline = time.monotonic() + _TIMEOUT
    # Spool AGY stdout locally. Codex's only result channel is its -o file.
    with reply.open("xb") if role == "agy" else open(os.devnull, "wb") as out:
        proc = subprocess.Popen(
            command, cwd=cwd, env=_environment(role, cwd), shell=False,
            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    status = proc.wait(timeout=min(0.25, remaining))
                    break
                except subprocess.TimeoutExpired:
                    try:
                        _check_file(reply.lstat())
                    except FileNotFoundError:
                        pass  # Codex writes its result just before exiting.
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=3)
            raise
    if status:
        raise RoleCLIError("cli_failed")
    _check_file(reply.lstat())
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(reply, flags), "rb") as stream:
        _check_file(os.fstat(stream.fileno()))
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise RoleCLIError("output_too_large")
    return raw


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise RoleCLIError("duplicate_key")
        obj[key] = value
    return obj


def ask(role: str, prompt: str, schema: dict) -> dict:
    """Call a fixed reviewer in a fresh workspace. Never log a command or reply."""
    if os.getenv("CW_ENABLE_AGENTS") != "1":
        raise RoleCLIError("disabled")
    if type(role) is not str or role not in ("agy", "codex"):
        raise RoleCLIError("invalid_role")
    if (type(prompt) is not str or not prompt.strip() or "\x00" in prompt
            or prompt.lstrip().startswith(("-", "/")) or type(schema) is not dict):
        raise RoleCLIError("invalid_input")
    failure = "invalid_input"
    try:
        text = json.dumps(schema, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if max(len(prompt.encode()), len(text.encode())) > _LIMIT:
            raise RoleCLIError("input_too_large")
        failure = "cli_io"
        with tempfile.TemporaryDirectory(prefix="cw-role-", dir="/tmp") as directory:
            cwd = Path(directory)
            reply = cwd / "reply.json"
            command = _command(role, prompt, text, cwd, reply)
            raw = _run(role, command, cwd, reply)
        failure = "invalid_output"
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(result, dict):
            raise RoleCLIError(failure)
        if role == "agy":
            if result.get("error") or str(result.get("status","")).lower() in (
                    "error","failed","cancelled","timeout","interrupted"):
                raise RoleCLIError("cli_failed")
            result = result.get("structured_output")
            if not isinstance(result, dict):
                raise RoleCLIError("invalid_output")
        # Reject nonfinite floats (including overflow) and unpaired surrogates.
        json.dumps(result, allow_nan=False, ensure_ascii=False).encode("utf-8")
        return result
    except RoleCLIError as exc:
        failure = str(exc)
    except (TimeoutError, subprocess.TimeoutExpired):
        failure = "timeout"
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
        pass
    # Do not chain exceptions containing argv, paths or the original payload.
    raise RoleCLIError(failure)
