"""OpenCode CLI adapter: explicit, noninteractive, task-scoped execution.

OpenCode is a third-party CLI. Its permissions, authentication and models must be
configured by the operator. This adapter never silently approves actions.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

# Keep platform startup/config variables; provider credentials require explicit opt-in.
_OS_ENV = frozenset({
    "PATH", "HOME", "USER", "USERNAME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
    "TMP", "TEMP", "TMPDIR", "SYSTEMROOT", "SYSTEMDRIVE", "PROGRAMDATA", "WINDIR", "COMSPEC", "PATHEXT",
    "LANG", "LC_ALL", "TERM", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
})


def ensure_installed(profile):
    """Reject missing executables before the orchestrator claims a task."""
    binary = profile["argv"][0]
    if not shutil.which(binary):
        raise ValueError(f"OpenCode runner executable not found: {binary}. Install OpenCode and verify PATH.")


def _environment(profile, task_id, profile_name, prompt_file):
    wanted = _OS_ENV | set(profile.get("env_allowlist", []))
    # Windows environment variable names are case-insensitive.
    upper_wanted = {x.upper() for x in wanted}
    env = {k: v for k, v in os.environ.items() if k.upper() in upper_wanted}
    env.update({"UASEF_TASK_ID": task_id, "UASEF_RUN_PROFILE": profile_name,
                "UASEF_PROMPT_FILE": str(prompt_file)})
    return env


def _failure_kind(error):
    if not isinstance(error, dict):
        return "runner_error"
    message = str(error.get("message", "")).lower()
    if error.get("status") == 429 or re.search(r"quota|usage limit|rate limit|out of credits|insufficient credits", message):
        return "usage_limit"
    if "model unavailable" in message:
        return "model_unavailable"
    return "runner_error"


def _inspect_events(log_path, summary_path=None):
    """Inspect NDJSON for explicit errors; never claim task correctness from events."""
    events = 0
    errors = []
    session_ids = set()
    answer_session = None
    completed = malformed = False
    tools = failed_tools = edits = 0
    retries = 0
    with Path(log_path).open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except (ValueError, RecursionError):
                malformed = True
                continue
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                malformed = True
                continue
            events += 1
            part = item.get("part")
            session = item.get("sessionID")
            if not isinstance(session, str) or not session.strip():
                session = None
            # A stop belongs to the immediately preceding answer. An old stop
            # cannot certify a truncated continuation or another session.
            completed = False
            if item["type"] == "tool_use" and isinstance(part, dict):
                tools += 1
                state = part.get("state")
                status = state.get("status") if isinstance(state, dict) else None
                failed_tools += status == "error"
                edits += status == "completed" and part.get("tool") in ("edit", "write", "apply_patch")
            if item["type"] == "retry":
                retries += 1
            if (item["type"] == "text" and isinstance(part, dict) and part.get("type") == "text"
                    and isinstance(part.get("text"), str) and part["text"].strip()):
                answer_session = session
            else:
                completed = (item["type"] == "step_finish" and session is not None
                             and answer_session == session and isinstance(part, dict)
                             and part.get("reason") == "stop")
                answer_session = None
            if (item["type"] == "error" or
                (isinstance(part, dict) and
                 (part.get("type") == "error" or part.get("error") or part.get("reason") == "error"))):
                errors.append(_failure_kind(item.get("error")))
            for key in ("sessionID", "sessionId", "session_id"):
                if isinstance(item.get(key), str):
                    session_ids.add(item[key])
    summary = {"format": "opencode-ndjson", "events": events,
               "errors": errors[:20], "session_ids": sorted(session_ids),
               "completed": completed and not malformed and not errors and len(session_ids) == 1,
               "tools": tools, "failed_tools": failed_tools, "edit_calls": edits,
               "retries": retries, "verified": False}
    if errors:
        summary["failure_kind"] = errors[-1]
    elif malformed:
        summary["failure_kind"] = "malformed_output"
    elif len(session_ids) > 1:
        summary["failure_kind"] = "mixed_sessions"
    elif not events:
        summary["failure_kind"] = "empty_output"
    elif not summary["completed"]:
        summary["failure_kind"] = "incomplete"
    if summary_path is not None:
        Path(summary_path).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def diagnose(args):
    """Read a bounded local event stream without invoking a runner or writing a summary."""
    path = Path(args.log)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 10485760:
            raise ValueError("Expected a regular OpenCode log of at most 10 MiB")
        summary = _inspect_events(path)
    except OSError:
        raise ValueError("Cannot read OpenCode log") from None
    report = {key: summary[key] for key in ("events", "tools", "failed_tools", "edit_calls",
                                           "retries", "completed", "verified")}
    report["sessions"] = len(summary["session_ids"])
    report["status"] = summary.get("failure_kind", "response_complete")
    print(json.dumps(report, indent=2))
    return 0 if summary["completed"] else 1


def builder_config(profile):
    """Limit the tools of standalone OpenCode sessions. This is not OS isolation."""
    rules = [{"action": "*", "resource": "*", "effect": "deny"}]
    for tool in ("read", "grep", "glob"):
        rules.append({"action": tool, "resource": "*", "effect": "allow"})
    if profile["agent"] == "build":
        rules.append({"action": "edit", "resource": "*", "effect": "allow"})
        for command in ("npm test", "npm run test:ui", "git diff", "git status --short"):
            rules.append({"action": "shell", "resource": command, "effect": "allow"})
    for path in (".git/*", ".uasef/*", ".github/*", "data/*", ".env*", "*.sqlite*", "*.pem", "*.key"):
        for action in ("edit", "read"):
            rules.append({"action": action, "resource": "**/" + path, "effect": "deny"})
    return json.dumps({"permissions": rules})


def execute_opencode(profile_name, profile, prompt_path, log_path, cwd, task_id, timeout, cancel_check=None):
    """Attach a private standalone prompt or a project-local managed task."""
    workspace = Path(cwd).resolve()
    source = Path(prompt_path).resolve()
    # Only attach the already scoped prompt; never allow arbitrary external files.
    relative = Path(".uasef") / "runs" / source.parent.name / "opencode-task.md"
    standalone = profile.get("standalone") is True
    if standalone:
        # --file reads the host-prepared attachment. Never write to a checkout
        # under review or copy its private prompt into untracked source files.
        attachment = source
    else:
        attachment = workspace / relative
        attachment.parent.mkdir(parents=True, exist_ok=True)
        ignored = workspace / ".uasef" / ".gitignore"
        if not ignored.exists():
            ignored.write_text("runs/\nworktrees/\nsessions/\n", encoding="utf-8")
        shutil.copyfile(source, attachment)
    command = list(profile["argv"]) + ["run", "--format", "json",
               "--agent", profile.get("agent", "build")]
    if profile.get("model"):
        command.extend(["--model", profile["model"]])
    if standalone:
        command.append("--standalone")
    command.extend(["--file", str(attachment),
                    "Follow the attached UASEF task instructions, including its output format. "
                    "Work only within the authorized scope. Do not self-approve."])
    env = _environment(profile, task_id, profile_name, attachment)
    if standalone:
        env["OPENCODE_CONFIG_CONTENT"] = builder_config(profile)
    stderr_path = Path(log_path).with_name("runner.stderr.log")
    summary_path = Path(log_path).with_name("opencode-summary.json")
    from .managed_process import run
    code, error = run(command, workspace, env, timeout, log_path,
                      stderr_path=stderr_path, cancel_check=cancel_check,
                      max_output_bytes=profile.get("max_output_bytes", 1048576))
    if code and (not standalone or not Path(log_path).is_file()):
        return code, error or f"OpenCode exited {code}; inspect runner logs"
    summary = _inspect_events(log_path, summary_path)
    if standalone and code == 124 and summary["tools"] and not summary["edit_calls"] and profile["agent"] == "build":
        return code, "OpenCode timed out without a completed edit tool call. Inspect the diff and narrow the request."
    if summary.get("failure_kind") == "usage_limit":
        return code or 1, "OpenCode usage limit reached. Check partial work before retrying."
    if summary.get("failure_kind") == "model_unavailable":
        return code or 1, "OpenCode model unavailable. Check your selected provider/model."
    if code:
        return code, error or f"OpenCode exited {code}; inspect opencode-summary.json"
    if summary["errors"]:
        return 1, "OpenCode emitted error events; inspect opencode-summary.json"
    if summary["events"] == 0:
        return 1, "OpenCode returned no JSON events; check CLI version and logs"
    if standalone and (not summary["completed"] or len(summary["session_ids"]) != 1):
        return 1, "OpenCode did not finish a single session with a final answer"
    return 0, ""
