"""Codex CLI runner. A completed turn is a submission, never an approval."""
import json
import os
from pathlib import Path
import re
import shutil
import sys

from .managed_process import run
from .opencode import _environment


def command(profile):
    if len(profile["argv"]) != 1:
        raise ValueError("Codex argv must contain only the executable")
    mode = profile.get("sandbox", "read-only")
    if mode not in ("read-only", "workspace-write"):
        raise ValueError("Codex requires read-only or workspace-write sandbox")
    args = [profile["argv"][0], "exec", "--sandbox", mode, "--ephemeral", "--json"]
    model = profile.get("model")
    if model is not None:
        if not isinstance(model, str) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,99}", model):
            raise ValueError("Invalid Codex model")
        args.extend(["--model", model])
    return args + ["-"]


def ensure_installed(profile):
    if not shutil.which(profile["argv"][0]):
        raise ValueError("Codex CLI not found. Check your runner path and login.")


def inspect_log(path):
    completed = failed = response = usage_limit = False
    commands = errors = 0
    with Path(path).open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind in ("turn.failed", "error"):
                failed = True
                # Only classify provider events. Never copy raw messages into the summary.
                detail = str(event.get("error") or event.get("message") or "").lower()
                usage_limit |= any(key in detail for key in ("usage limit", "usage_limit_reached", "insufficient_quota"))
            completed |= kind == "turn.completed"
            item = event.get("item")
            if kind == "item.completed" and isinstance(item, dict) and item.get("type") == "command_execution":
                commands += 1
                errors += int(item.get("exit_code") != 0)
            if kind == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message":
                response |= isinstance(item.get("text"), str) and bool(item["text"].strip())
    summary = {"completed": completed, "failed": failed, "response": response, "verified": False,
               "commands": commands, "unsuccessful_commands": errors}
    if usage_limit:
        summary["failure_kind"] = "usage_limit"
    return summary


def environment(profile, task, name, prompt):
    env = _environment(profile, task, name, prompt)
    # An absolute invocation of a venv's CLI does not activate that venv.
    # Prefer the same installed launcher for nested plan/brief lookups.
    if sys.prefix != sys.base_prefix:
        scripts = Path(sys.executable).parent
        if (scripts / ("uasef.exe" if os.name == "nt" else "uasef")).is_file():
            env["PATH"] = str(scripts) + os.pathsep + env.get("PATH", "")
    return env


def execute(name, profile, prompt, log, cwd, task, timeout, cancel):
    code, error = run(command(profile), cwd, environment(profile, task, name, prompt),
                      timeout, log, stdin_path=prompt, stderr_path=log.with_name("runner.stderr.log"),
                      cancel_check=cancel, max_output_bytes=profile.get("max_output_bytes", 1048576))
    if code and not log.is_file():
        return code, error
    summary = inspect_log(log)
    summary["exit_code"] = code
    summary["failed"] |= bool(code)
    log.with_name("codex-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if error:
        return code or 1, error
    if summary.get("failure_kind") == "usage_limit":
        return code or 1, "Codex usage limit reached. Inspect any partial changes before retrying."
    if code:
        return code, f"Codex exited with code {code}. Inspect the local logs and any partial changes."
    if summary["failed"] or not summary["completed"] or not summary["response"]:
        return 1, "Codex did not produce a successful completed turn with a response"
    return 0, ""
