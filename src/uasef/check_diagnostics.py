"""Emit fixed failure categories and matching committed test locations only."""
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

from . import managed_process


KINDS = (
    ("timeout", r"TimeoutError\b|Timeout \d+ms exceeded|timed out"),
    ("assertion", r"\bAssertionError\b|\bERR_ASSERTION\b|^E +assert "),
    ("dependency", r"\bModuleNotFoundError\b|\b(?:ERR_)?MODULE_NOT_FOUND\b"),
    ("syntax", r"\bSyntaxError\b"),
    ("type", r"\bTypeError\b"),
)
SOURCE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,240}\.(?:py|[cm]?[jt]sx?)")


def location(project, head, argv, output):
    # Never use a path supplied by a failing process for file or Git access.
    # Only a literal relative script path in the committed command is eligible.
    root = Path(project).resolve().as_posix()
    normalized = unquote(output.replace("\\", "/"))
    for arg in argv[1:]:
        name = arg.removeprefix("./")
        if not SOURCE.fullmatch(name) or any(part in ("", ".", "..") for part in name.split("/")):
            continue
        file = re.escape(root.rstrip("/") + "/" + name)
        if name.endswith(".py"):
            frames = re.findall(r'^[ \t]*File "' + file + r'", line ([1-9]\d{0,6})\b', normalized, re.M)
            if not frames:
                continue
            line = frames[-1]
        else:
            match = re.search(r"^[ \t]*at (?:async )?(?:[^\n(]{0,180}\()?(?:file:///?)?" +
                              file + r":([1-9]\d{0,6}):\d{1,7}\)?(?: \{)?[ \t\r]*$", normalized, re.M)
            if not match:
                continue
            line = match[1]
        try:
            tracked = subprocess.run(["git", "--literal-pathspecs", "ls-tree", "-z", head, "--", name],
                                     cwd=project, capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if (tracked.returncode == 0 and tracked.stdout.startswith((b"100644 blob ", b"100755 blob "))
                and tracked.stdout.endswith(b"\t" + name.encode("ascii") + b"\0")):
            return {"file": name, "line": int(line)}
    return {}


def run(project, head, argv, timeout):
    # Windows can supply an 8.3 alias for TEMP. Launch from the same
    # canonical directory we match against in Python and Node frames.
    project = Path(project).resolve()
    tail = bytearray()
    try:
        code, error = managed_process.run(argv, project, None, timeout, None, output_tail=tail)
        if code == 0:
            return code, None
        if error:
            kind = {124: "timeout", 125: "runner_error", 127: "launch_failed",
                    130: "interrupted"}.get(code, "runner_error")
            return code, {"kind": kind}
        output = tail.decode("utf-8", errors="replace")
        kind = next((label for label, expression in KINDS if re.search(expression, output, re.M)), "exit")
        return code, {"kind": kind, **location(project, head, argv, output)}
    finally:
        tail.clear()
