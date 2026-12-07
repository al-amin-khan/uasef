"""Track bundled policy and skill copies and reconcile reviewed updates."""

import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

from .inception_state import atomic_write, require_state, serialize_update, state_path, write_json

MANIFEST = ".uasef/instruction-resources.json"
POLICIES = ".uasef/policies/"
AGENT_SKILLS = ".agents/skills/"
CLAUDE_SKILLS = ".claude/skills/"
SHA256 = re.compile(r"[a-f0-9]{64}")


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def project_file(project, relative):
    path = project / relative
    # Do not read or replace a linked file or write through a linked parent.
    if path.resolve() != path or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Unsafe instruction resource: {relative}")
    return path


def catalog(root, claude=False):
    sources = {POLICIES + policy.name: policy for policy in (root / "policies").glob("*.md") if policy.is_file()}
    skills = root / "skills"
    for asset in skills.rglob("*"):
        relative = asset.relative_to(skills)
        if len(relative.parts) > 1 and asset.is_file():
            sources[AGENT_SKILLS + relative.as_posix()] = asset
    if claude:
        sources.update({CLAUDE_SKILLS + path.removeprefix(AGENT_SKILLS): source
                        for path, source in list(sources.items()) if path.startswith(AGENT_SKILLS)})
    return sources


def load_manifest(project):
    path = project_file(project, MANIFEST)
    if not path.is_file():
        return {}
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("files"), dict):
        raise ValueError("Invalid instruction resource manifest")
    for name, record in value["files"].items():
        parts = PurePosixPath(name).parts
        if (not name.startswith((POLICIES, AGENT_SKILLS, CLAUDE_SKILLS)) or len(parts) < 3
                or name != PurePosixPath(name).as_posix() or ".." in parts or "\\" in name or ":" in name
                or not isinstance(record, dict) or not isinstance(record.get("sha256"), str)
                or not SHA256.fullmatch(record["sha256"]) or not isinstance(record.get("framework_version"), str)):
            raise ValueError("Invalid instruction resource manifest entry")
    return value["files"]


def save_manifest(project, records):
    write_json(project_file(project, MANIFEST), {"schema_version": 1, "files": dict(sorted(records.items()))})


def read_local(target):
    try:
        return target.read_bytes()
    except FileNotFoundError:
        return None


def install(root, project, adapter, version):
    records = load_manifest(project)
    before = records.copy()
    for relative, source in catalog(root, claude=adapter in ("all", "claude")).items():
        destination = project_file(project, relative)
        bundled = source.read_bytes()
        local = read_local(destination)
        if local is None:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as stream:
                stream.write(bundled)
            local = bundled
        if local == bundled:
            sha = digest(local)
            if records.get(relative, {}).get("sha256") != sha:
                records[relative] = {"framework_version": version, "sha256": sha}
    if before != records or not project_file(project, MANIFEST).exists():
        save_manifest(project, records)


def inspect_resource(project, relative, source, record):
    target = project_file(project, relative)
    local = read_local(target)
    bundled = source.read_bytes() if source else None
    local_sha, bundled_sha = digest(local), digest(bundled)
    baseline = record.get("sha256")
    if source is None:
        status = "retired"
    elif local is None:
        status = "missing"
    elif baseline is None:
        status = "untracked"
    elif local_sha == bundled_sha:
        status = "current"
    elif local_sha == baseline:
        status = "update_available"
    elif bundled_sha == baseline:
        status = "locally_modified"
    else:
        status = "conflict"
    return {"path": relative, "status": status, "local_sha256": local_sha,
            "baseline_sha256": baseline, "baseline_version": record.get("framework_version"),
            "bundled_sha256": bundled_sha}, local, bundled


def project_catalog(project, root, records):
    claude = (project / CLAUDE_SKILLS).is_dir() or any(path.startswith(CLAUDE_SKILLS) for path in records)
    return catalog(root, claude=claude)


def open_project(project):
    from .cli import framework_root

    project = Path(project).resolve()
    require_state(state_path(project))
    records = load_manifest(project)
    return project, records, project_catalog(project, framework_root(), records)


def status_command(args):
    project, records, sources = open_project(args.project)
    rows = []
    for relative in sorted(records.keys() | sources.keys()):
        row, _, _ = inspect_resource(project, relative, sources.get(relative), records.get(relative, {}))
        rows.append(row)
    if args.json:
        print(json.dumps({"schema_version": 1, "resources": rows}, indent=2))
        return
    for row in rows:
        print(f"{row['status']:17s} {row['path']}")


def selected_resource(args):
    project, records, sources = open_project(args.project)
    if args.path not in sources:
        raise ValueError("Choose a path currently bundled by UASEF from 'uasef resources status'.")
    row, local, bundled = inspect_resource(project, args.path, sources[args.path], records.get(args.path, {}))
    return project, records, row, local, bundled


def diff_command(args):
    _, _, row, local, bundled = selected_resource(args)
    print(f"Bundled SHA-256: {row['bundled_sha256']} ({row['status']})")
    for line in difflib.unified_diff(
        (local or b"").decode("utf-8").splitlines(keepends=True),
        bundled.decode("utf-8").splitlines(keepends=True),
        fromfile="project/" + args.path, tofile="bundled/" + args.path,
    ):
        sys.stdout.write(line if line.endswith("\n") else line + "\n")


@serialize_update
def apply_command(args):
    from .cli import VERSION

    project, records, row, local, bundled = selected_resource(args)
    if args.sha256 != row["bundled_sha256"]:
        raise ValueError("Bundled instructions changed or the hash is incorrect. Review the diff again.")
    if row["status"] not in ("current", "update_available"):
        raise ValueError(f"Cannot apply to a {row['status']} file. Review and reconcile the local copy manually.")
    if row["status"] == "update_available":
        atomic_write(project_file(project, args.path), bundled, expected=local)
    if row["baseline_sha256"] != args.sha256:
        records[args.path] = {"framework_version": VERSION, "sha256": args.sha256}
        save_manifest(project, records)
    print(f"Current instructions verified: {args.path}")


def attach(sub):
    commands = sub.add_parser("resources", help="Review and reconcile bundled policies and skills")
    actions = commands.add_subparsers(dest="resource_action", required=True)
    for name, handler in (("status", status_command), ("diff", diff_command), ("apply", apply_command)):
        action = actions.add_parser(name)
        action.add_argument("--project", default=".")
        action.set_defaults(func=handler)
        if name != "status":
            action.add_argument("path")
        if name == "status":
            action.add_argument("--json", action="store_true")
        if name == "apply":
            action.add_argument("--sha256", required=True, help="Bundled SHA-256 printed by the reviewed diff")
