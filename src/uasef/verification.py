"""Explicit command execution with commit-bound, locally asserted receipts."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from . import memory

POLICY_PATH = ".uasef/verification-policy.json"


def revision(project):
    root = Path(project).resolve()
    top = memory.git(root, "rev-parse", "--show-toplevel", required=True)
    if Path(top).resolve() != root:
        raise ValueError("Verification requires the Git repository root")
    head = memory.git(root, "rev-parse", "HEAD", required=True)
    dirty = memory.git(root, "status", "--porcelain", "--untracked-files=all", "--", ".",
                       ":(exclude).uasef/verification/**", required=True)
    if dirty:
        raise ValueError("Commit or remove working-tree changes before verification")
    return head


def folder(project):
    root = Path(project).resolve()
    path = root / ".uasef/verification"
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("Unsafe verification directory")
    return path


def resolve_command(argv):
    if os.name == "nt" and Path(argv[0]).name == argv[0]:
        # CreateProcess may search the launching executable's directory before PATH.
        executable = shutil.which(argv[0], path=os.environ.get("PATH"))
        if executable:
            return [executable, *argv[1:]]
    return argv


def run_command(project, argv, timeout):
    # Test output can contain credentials. Receipts retain exit status only.
    try:
        result = subprocess.run(resolve_command(argv), cwd=project, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
        return result.returncode
    except subprocess.TimeoutExpired:
        return 124
    except OSError:
        return 127


def current_revision(project, head):
    try:
        return revision(project) == head
    except ValueError:
        return False


def save(project, row):
    row["id"] = "VER-" + uuid.uuid4().hex
    row["finished_at"] = memory.stamp()
    target = folder(project)
    target.mkdir(parents=True, exist_ok=True)
    with (target / (row["id"] + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(row, stream, indent=2)
    return row


def execute(project, argv, timeout=300):
    if not argv or not 1 <= timeout <= 3600:
        raise ValueError("Provide a command and timeout between 1 and 3600 seconds")
    head = revision(project)
    started = memory.stamp()
    code = run_command(project, argv, timeout)
    unchanged = current_revision(project, head)
    return save(project, {"schema_version": 1, "commit": head, "argv": argv,
                          "started_at": started, "exit_code": code,
                          "unchanged": unchanged, "passed": code == 0 and unchanged})


def read_policy(project):
    root = Path(project).resolve()
    path = root / POLICY_PATH
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("Unsafe verification policy path")
    if not path.exists():
        return {"required": False}, None
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict) or not isinstance(value.get("required"), bool):
        raise ValueError("Invalid verification policy: expected required boolean")
    if "defer_execution_memory" in value and not isinstance(value["defer_execution_memory"], bool):
        raise ValueError("defer_execution_memory must be a boolean")
    if "checks" in value:
        checks = value["checks"]
        if value["required"] is not True or not isinstance(checks, dict) or not checks:
            raise ValueError("Named verification requires required=true and a nonempty checks object")
        for name, check in checks.items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) or not isinstance(check, dict):
                raise ValueError("Invalid verification check name or definition")
            argv = check.get("argv")
            timeout = check.get("timeout", 300)
            if (set(check) - {"argv", "timeout"} or not isinstance(argv, list) or not argv
                    or not all(isinstance(arg, str) and "\0" not in arg for arg in argv) or not argv[0].strip()
                    or type(timeout) is not int or not 1 <= timeout <= 3600):
                raise ValueError(f"Invalid command or timeout for verification check {name}")
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return value, hashlib.sha256(canonical).hexdigest()


def defer_execution_memory(project):
    try:
        policy, _ = read_policy(project)
    except (OSError, ValueError):
        return False
    return policy.get("defer_execution_memory", False)


def committed_policy(project):
    text = memory.git(project, "show", f"HEAD:./{POLICY_PATH}")
    return json.loads(text.lstrip("\ufeff")) if text is not None else None


def require_committed_policy(project, policy):
    if committed_policy(project) != policy:
        raise ValueError(f"Commit the named verification policy at {POLICY_PATH} before using it")


def acceptance_hash(task):
    return hashlib.sha256(task["acceptance"].encode("utf-8")).hexdigest()


def load_task(project, task_id):
    from . import orchestrator
    with orchestrator.db(project) as conn:
        return orchestrator.task(conn, task_id)


def execute_suite(project, jobs=1, *, diagnostics=False):
    if not 1 <= jobs <= 8:
        raise ValueError("Verification jobs must be between 1 and 8")
    head = revision(project)
    policy, policy_hash = read_policy(project)
    if "checks" not in policy:
        raise ValueError(f"Configure named checks in {POLICY_PATH} first")
    require_committed_policy(project, policy)
    started = memory.stamp()
    unchanged = current_revision(project, head)
    checks = sorted(policy["checks"].items())
    results = []

    def check_one(item):
        name, check = item
        if not unchanged or (jobs > 1 and not current_revision(project, head)):
            return {"name": name, "status": "NOT_RUN", "reason": "Repository changed"}, False
        timeout = check.get("timeout", 300)
        hint = None
        if diagnostics:
            from . import check_diagnostics
            code, hint = check_diagnostics.run(project, head, resolve_command(check["argv"]), timeout)
        else:
            code = run_command(project, check["argv"], timeout)
        clean = current_revision(project, head)
        row = {"name": name, "status": "PASS" if code == 0 and clean else "FAIL", "exit_code": code}
        if diagnostics and not clean:
            row["diagnostic"] = {"kind": "repository_changed"}
        elif hint:
            row["diagnostic"] = hint
        return row, clean

    if jobs == 1:
        for item in checks:
            row, unchanged = check_one(item)
            results.append(row)
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for row, clean in pool.map(check_one, checks):
                results.append(row)
                unchanged = unchanged and clean
        unchanged = unchanged and current_revision(project, head)
    return {"commit": head, "policy_sha256": policy_hash, "started_at": started,
            "checks": results, "unchanged": unchanged,
            "passed": unchanged and all(check["status"] == "PASS" for check in results)}


def execute_required(project, task_id):
    task = load_task(project, task_id)
    report = execute_suite(project)
    return save(project, {**report, "schema_version": 2, "task": task_id,
                          "acceptance_sha256": acceptance_hash(task)})


def require_current(project, identifier, task=None, require_named=False):
    if not re.fullmatch(r"VER-[a-f0-9]{32}", identifier):
        raise ValueError("Invalid verification ID")
    path = folder(project) / (identifier + ".json")
    if path.is_symlink():
        raise ValueError("Unsafe verification receipt")
    raw = path.read_bytes()
    row = json.loads(raw)
    if (not isinstance(row, dict) or row.get("schema_version") not in (1, 2) or row.get("id") != identifier
            or row.get("passed") is not True or row.get("unchanged") is not True
            or row.get("commit") != revision(project)):
        raise ValueError("Verification failed or is stale; rerun against the current clean commit")
    if row["schema_version"] == 2:
        require_named_current(project, row, task)
    elif require_named or row.get("exit_code") != 0:
        raise ValueError("A passing named verification receipt is required; run verification with --task")
    return hashlib.sha256(raw).hexdigest()


def require_named_current(project, row, task):
    policy, policy_hash = read_policy(project)
    if "checks" not in policy or row.get("policy_sha256") != policy_hash:
        raise ValueError("Verification policy changed; rerun the named checks")
    require_committed_policy(project, policy)
    task_id = row.get("task")
    if not isinstance(task_id, str):
        raise ValueError("Verification receipt has no task ID")
    if task is None:
        task = load_task(project, task_id)
    if task_id != task["id"] or row.get("acceptance_sha256") != acceptance_hash(task):
        raise ValueError("Verification receipt does not match this task and its current acceptance criteria")
    expected = [{"name": name, "status": "PASS", "exit_code": 0} for name in sorted(policy["checks"])]
    if row.get("checks") != expected:
        raise ValueError("Verification receipt is missing passing results for required checks")


def gate(project, identifier=None, task=None):
    policy, _ = read_policy(project)
    if "checks" not in policy:
        committed = committed_policy(project)
        if isinstance(committed, dict) and "checks" in committed:
            raise ValueError(f"Restore the committed named verification policy at {POLICY_PATH}")
    if policy["required"] and not identifier:
        raise ValueError("Project policy requires --verification VER-ID")
    if identifier:
        return require_current(project, identifier, task, require_named="checks" in policy)
    return None


def run(args):
    if args.verification_action == "ci":
        from . import release_bundle
        if args.include and not args.bundle:
            raise ValueError("--include requires --bundle")
        if args.bundle:
            target = release_bundle.validate(args.project, args.bundle, args.include)
        report = execute_suite(args.project, jobs=args.jobs, diagnostics=args.diagnostics)
        if args.bundle and report["passed"]:
            report["bundle"] = release_bundle.build(args.project, target, args.include, report["commit"])
        print(json.dumps({**report, "schema_version": 1, "kind": "application_verification",
                          "finished_at": memory.stamp()}, indent=2))
        return 0 if report["passed"] else 1
    if args.verification_action == "check":
        require_current(args.project, args.id)
        print("Verification matches current clean commit; receipt is a local assertion")
        return 0
    argv = args.argv[1:] if args.argv and args.argv[0] == "--" else args.argv
    if args.task is not None:
        if argv or args.timeout is not None:
            raise ValueError("--task runs policy commands and cannot be combined with a command or --timeout")
        row = execute_required(args.project, args.task)
    else:
        row = execute(args.project, argv, 300 if args.timeout is None else args.timeout)
    print(json.dumps(row, indent=2))
    return 0 if row["passed"] else 1


def attach(sub):
    import argparse
    q = sub.add_parser("verification", help="Execute explicit checks tied to a clean Git commit")
    actions = q.add_subparsers(dest="verification_action", required=True)
    for name, help_text in (("run", "Run task verification or an explicit local command"),
                            ("check", "Revalidate a local verification receipt"),
                            ("ci", "Emit the committed application checks as JSON without task state")):
        p = actions.add_parser(name, help=help_text)
        p.add_argument("--project", default=".")
        p.set_defaults(func=run)
        if name == "ci":
            p.add_argument("--diagnostics", action="store_true",
                           help="Classify failures and locate committed test frames without saving output")
            p.add_argument("--jobs", type=int, default=1, help="Parallel independent application checks (1-8)")
            p.add_argument("--bundle", help="Write a new release ZIP outside the project on success")
            p.add_argument("--include", action="append", help="Exact tracked file to package, repeat per file")
        if name == "run":
            p.add_argument("--task", help="Run the committed required checks for this task")
            p.add_argument("--timeout", type=int)
            p.add_argument("argv", nargs=argparse.REMAINDER)
        elif name == "check":
            p.add_argument("id")
