"""Offline, standard-library-only UASEF CLI.

This CLI tracks task transitions and checks basic artifact readiness. It does not
execute or authenticate AI agents, prove content quality, or deploy anything.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import sys

from . import PROJECT_VERSIONS, __version__ as VERSION, instruction_resources
from .inception_state import LOCAL_IGNORES, require_state, serialize_update, state_path, write_json, writer_lock

TASK_RE = re.compile(r"^INIT-0(?:0[1-9]|1[0-6])$")
SLUG_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
SKILL_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
PLACEHOLDER_TOKENS = ("TODO:", "{{", "[FILL IN]", "PLACEHOLDER:")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def framework_root():
    # Prefer bundled resources for normal pip installs, independent of cwd.
    bundled = Path(__file__).resolve().parent / "_resources"
    if (bundled / "workflows" / "inception.json").is_file():
        return bundled
    # Editable development installs use the canonical checkout resources.
    root = Path(__file__).resolve().parents[2]
    if not (root / "workflows" / "inception.json").is_file():
        raise RuntimeError("Framework resources not found. Reinstall a complete UASEF wheel or editable source checkout.")
    return root


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load(project):
    target = state_path(project)
    require_state(target)
    state = read_json(target)
    if not isinstance(state, dict) or type(state.get("schema_version")) is not int or state["schema_version"] != 1:
        raise ValueError("Unsupported or malformed inception state schema")
    return state


def save(project, state):
    state["updated_at"] = now()
    write_json(state_path(project), state)
    from .memory import sync_after_state_change
    sync_after_state_change(project)


def log(state, action, task=None, note=""):
    state.setdefault("audit", []).append({"at": now(), "action": action, "task": task, "note": note})


def step(state, task_id):
    for item in state["tasks"]:
        if item["id"] == task_id:
            return item
    raise ValueError(f"Unknown task {task_id}; use 'uasef status'.")


def ready(state, item):
    return all(step(state, dep)["status"] == "completed" for dep in item["depends_on"])


def safe_relative(target, relative):
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Unsafe relative path: {relative}")
    return target / path


def write_if_missing(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(content, encoding="utf-8")


def copy_if_missing(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copy2(src, dst)


def install_adapter(root, project, adapter):
    if adapter in ("claude", "all"):
        write_if_missing(project / "CLAUDE.md", "# Agent instructions\n\nRead [AGENTS.md](AGENTS.md), follow framework policies, and use project-local skills.\n")
    if adapter in ("opencode", "all"):
        # OpenCode already discovers the canonical .agents/skills directory.
        # Do not duplicate skills into .opencode/skills and create precedence drift.
        for role in sorted((root / "agents").glob("*.md")):
            description = f"UASEF {role.stem.replace('-', ' ')} specialist; follow project governance and review gates."
            frontmatter = "---\n" + f"description: {json.dumps(description)}\nmode: subagent\n---\n\n"
            write_if_missing(project / ".opencode" / "agents" / role.name,
                             frontmatter + role.read_text(encoding="utf-8"))
    if adapter in ("copilot", "all"):
        write_if_missing(project / ".github" / "copilot-instructions.md", "Follow the repository [AGENTS.md](../../AGENTS.md), specifications and UASEF policies. Do not treat skills as executable guards.\n")
        for role in sorted((root / "agents").glob("*.md")):
            body = role.read_text(encoding="utf-8")
            copy_text = f"---\nname: {role.stem}\ndescription: UASEF {role.stem.replace('-', ' ')} specialist following repository governance.\n---\n\n" + body
            write_if_missing(project / ".github" / "agents" / (role.stem + ".agent.md"), copy_text)


def install_project_workflows(root, project):
    """Install portable workflow guidance without replacing project customizations."""
    for workflow in sorted((root / "workflows").glob("*.md")):
        copy_if_missing(workflow, project / ".uasef" / "workflows" / workflow.name)


def install_delivery(root, project, preset):
    if preset is None:
        return
    destinations = (
        project / ".uasef" / "verification-policy.json",
        project / ".github" / "workflows" / "uasef-verification.yml",
    )
    for target in destinations:
        if not target.resolve().is_relative_to(project) or target.is_symlink():
            raise ValueError(f"Unsafe delivery preset destination: {target}")
    sources = {target: (root / "templates" / "delivery" / preset / target.name).read_bytes()
               for target in destinations}
    for target, content in sources.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as stream:
                stream.write(content)
        except FileExistsError:
            continue


def init(args):
    if getattr(args, "interactive", False) or getattr(args, "draft", None) is not None:
        from .intake import collect
        if not collect(args):
            return 0
    p = Path(args.path).resolve()
    sp = state_path(p)
    if sp.exists():
        raise ValueError("Project already initialized; refusing to overwrite task state.")
    if p.exists() and any(p.iterdir()) and not args.existing:
        raise ValueError("Target is not empty. Pass --existing to add UASEF safely without overwriting files.")
    with writer_lock(sp):
        if sp.exists():
            raise ValueError("Project already initialized; refusing to overwrite task state.")
        initialize_project(p, args)


def initialize_project(p, args):
    root = framework_root()
    name = args.name or p.name
    if getattr(args, "git_hooks", False):
        copy_if_missing(root / "lefthook.yml", p / "lefthook.yml")
    idea = args.idea or "Not provided. Describe the problem during INIT-001."
    workflow = read_json(root / "workflows" / "inception.json")
    tasks = []
    for t in workflow["tasks"]:
        tasks.append({**t, "status": "pending", "started_at": None, "finished_at": None, "evidence": []})
        for output in t["outputs"]:
            src = safe_relative(root / "templates", output)
            if not src.is_file():
                raise ValueError(f"Missing template {src}")
            copy_if_missing(src, safe_relative(p, output))
    for source, dest in [("templates/AGENTS.md", "AGENTS.md"),
                         ("templates/README.project.md", "README.md")]:
        copy_if_missing(root / source, p / dest)
    # Keep human-readable metadata consistent with the machine-readable task state.
    project_yaml = p / "project.yaml"
    if not project_yaml.exists():
        project_yaml.write_text(
            "project:\n" +
            f"  name: {json.dumps(name, ensure_ascii=False)}\n" +
            f"  description: {json.dumps(idea, ensure_ascii=False)}\n" +
            "  lifecycle: inception\n  framework: uasef\n" +
            f"  framework_version: {json.dumps(VERSION)}\n" +
            "  stack: null\n  source_of_truth: docs/\n  task_state: .uasef/state.json\n",
            encoding="utf-8")
    intake = p / "docs" / "00-inception" / "idea-brief.md"
    if idea != "Not provided. Describe the problem during INIT-001.":
        with intake.open("a", encoding="utf-8") as f:
            f.write("\n## Original user idea (unverified intake)\n\n" + idea + "\n")
    instruction_resources.install(root, p, args.adapter, VERSION)
    for role in (root / "agents").glob("*.md"):
        copy_if_missing(role, p / ".uasef" / "roles" / role.name)
    install_project_workflows(root, p)
    install_delivery(root, p, getattr(args, "delivery", None))
    copy_if_missing(root / "templates" / "docs" / "02-design" / "previews" / "README.md",
                    p / "docs" / "02-design" / "previews" / "README.md")
    install_adapter(root, p, args.adapter)
    state = {"schema_version": 1, "framework_version": VERSION, "name": name,
             "idea": idea, "created_at": now(), "updated_at": now(),
             "tasks": tasks, "audit": []}
    log(state, "init", note=f"adapter={args.adapter}")
    # Execution state is project-local and deliberately excluded from Git by default.
    preset = "runners.codex.json" if getattr(args, "harness", None) == "codex" else "runners.json"
    write_if_missing(p / ".uasef" / "runners.json", (root / "templates" / preset).read_text(encoding="utf-8"))
    install_project_ignores(p)
    save(p, state)
    from .memory import initialize, sync
    initialize(p, idea)
    sync(p)
    print(f"Initialized {name} at {p}\nStart with: uasef next --project {p}")


def install_project_ignores(project):
    ignored = project / ".uasef" / ".gitignore"
    write_if_missing(ignored, "orchestration.sqlite3*\nruns/\nworktrees/\n")
    existing = ignored.read_text(encoding="utf-8").splitlines()
    additions = [pattern for pattern in ("sessions/", "verification/", "memory-search.sqlite3*", *LOCAL_IGNORES)
                 if pattern not in existing]
    if additions:
        with ignored.open("a", encoding="utf-8") as stream:
            stream.write("\n" + "\n".join(additions) + "\n")


@serialize_update
def upgrade(args):
    """Install missing tools into an existing supported project without clobbering."""
    root = framework_root()
    p = Path(args.project).resolve()
    state = load(p)
    if state.get("framework_version") not in PROJECT_VERSIONS:
        raise ValueError("Unsupported source framework version; review upgrade manually")
    if getattr(args, "git_hooks", False):
        copy_if_missing(root / "lefthook.yml", p / "lefthook.yml")
    instruction_resources.install(root, p, args.adapter, VERSION)
    for role in (root / "agents").glob("*.md"):
        copy_if_missing(role, p / ".uasef" / "roles" / role.name)
    install_project_workflows(root, p)
    install_delivery(root, p, getattr(args, "delivery", None))
    copy_if_missing(root / "templates" / "docs" / "02-design" / "previews" / "README.md",
                    p / "docs" / "02-design" / "previews" / "README.md")
    install_adapter(root, p, args.adapter)
    write_if_missing(p / ".uasef" / "runners.json", (root / "templates" / "runners.json").read_text(encoding="utf-8"))
    install_project_ignores(p)
    state["framework_version"] = VERSION
    log(state, "framework_upgrade", note="New files copied without replacing customized agent instructions")
    save(p,state)
    from .memory import initialize, sync
    initialize(p, state["idea"])
    sync(p)
    # Existing instructions are customized; add a dedicated discovery file only.
    write_if_missing(p / ".uasef" / "PROJECT-MEMORY.md",
                     "# Project memory\n\nRun `uasef memory brief` at session start. Read docs/project-memory/README.md. "
                     "Record decisions, reasons, corrections and next steps with `uasef memory add`.\n")
    print(f"Upgraded execution tools for {p} to UASEF {VERSION}. Review installed instructions with 'uasef resources status'.")


def status(args):
    state = load(args.project)
    print(f"{state['name']} | framework {state['framework_version']}")
    for item in state["tasks"]:
        dep = ",".join(item["depends_on"]) if item["depends_on"] else "-"
        suffix = " [READY]" if item["status"] == "pending" and ready(state, item) else ""
        print(f"{item['id']:8s} {item['status']:18s} {item['title']} (after {dep}){suffix}")


def next_tasks(args):
    state = load(args.project)
    for item in state["tasks"]:
        if item["status"] == "in_progress":
            print(f"CONTINUE {item['id']} {item['title']}: {', '.join(item['outputs'])}")
        if item["status"] == "awaiting_approval":
            print(f"APPROVAL {item['id']} {item['title']} (human review required)")
        if item["status"] == "pending" and ready(state, item):
            print(f"READY {item['id']} {item['title']} [role: {item['role']}]\n  Outputs: {', '.join(item['outputs'])}")


@serialize_update
def start(args):
    state = load(args.project)
    item = step(state, args.id)
    if item["status"] != "pending":
        raise ValueError(f"Cannot start {item['id']}: {item['status']}")
    if not ready(state, item):
        raise ValueError(f"Dependencies incomplete: {', '.join(d for d in item['depends_on'] if step(state,d)['status']!='completed')}")
    item["status"] = "in_progress"
    item["started_at"] = now()
    log(state, "start", item["id"])
    save(args.project, state)
    print(f"Started {item['id']}. Agent role: {item['role']}. Required outputs:\n" + "\n".join(item["outputs"]))


def check_outputs(project, outputs):
    errors = []
    for rel in outputs:
        path = safe_relative(Path(project).resolve(), rel)
        if not path.is_file():
            errors.append(f"Missing: {rel}")
            continue
        data = path.read_text(encoding="utf-8")
        if len(data.strip()) < 100 or any(marker in data for marker in PLACEHOLDER_TOKENS):
            errors.append(f"Unfinished template: {rel}; replace TODO/placeholder instructions and provide substantive content")
    return errors


@serialize_update
def complete(args):
    state = load(args.project)
    item = step(state, args.id)
    if item["status"] != "in_progress":
        raise ValueError("Only an in-progress task can be completed.")
    errors = check_outputs(args.project, item["outputs"])
    if errors:
        raise ValueError("\n".join(errors))
    for evidence in (args.evidence or []):
        if not safe_relative(Path(args.project).resolve(), evidence).is_file():
            raise ValueError(f"Evidence file not found: {evidence}")
    item["evidence"] = args.evidence or []
    if item["approval_required"]:
        item["status"] = "awaiting_approval"
        message = f"{item['id']} ready for human review. After reviewing artifacts: uasef approve {item['id']} --note 'reason'"
    else:
        item["status"] = "completed"
        item["finished_at"] = now()
        message = f"Completed {item['id']} (artifact presence verified; contents are NOT independently audited)."
    log(state, "complete", item["id"], note="artifact checks passed")
    save(args.project, state)
    print(message)


@serialize_update
def approve(args):
    state = load(args.project)
    item = step(state, args.id)
    if item["status"] != "awaiting_approval":
        raise ValueError("Only tasks awaiting approval can be approved.")
    if len(args.note.strip()) < 10:
        raise ValueError("Provide a meaningful approval note (at least 10 characters).")
    item["status"] = "completed"
    item["finished_at"] = now()
    item["approval_note"] = args.note
    log(state, "human_approval_recorded", item["id"], args.note)
    save(args.project, state)
    print(f"Recorded approval for {item['id']} (local declaration; no user authentication).")


def validate(args):
    p = Path(args.project).resolve()
    state = load(p)
    errors = []
    root = framework_root()
    ids = [t["id"] for t in state["tasks"]]
    expected = read_json(root / "workflows" / "inception.json")
    if ids != [t["id"] for t in expected["tasks"]]:
        errors.append("Workflow task IDs differ from reference manifest")
    for t in state["tasks"]:
        if t["status"] in ("completed", "awaiting_approval"):
            errors.extend(check_outputs(p, t["outputs"]))
        for dep in t["depends_on"]:
            if dep not in ids:
                errors.append(f"Unknown dependency {dep} for {t['id']}")
    for f in (p / ".agents" / "skills").glob("*/SKILL.md"):
        txt = f.read_text(encoding="utf-8")
        m = re.match(r"\A---\nname:\s*([^\n]+)\ndescription:\s*([^\n]+)\n---\n", txt)
        if not m or not SKILL_RE.fullmatch(m.group(1).strip()) or m.group(1).strip() != f.parent.name:
            errors.append(f"Invalid skill metadata: {f}")
    if not list((p / ".agents" / "skills").glob("*/SKILL.md")):
        errors.append("No agent skills installed")
    if errors:
        print("Validation failed:\n" + "\n".join("- " + e for e in errors))
        return 1
    print("Structural validation passed. This does NOT certify research accuracy, security or software readiness.")
    return 0


def handoff(args):
    p = Path(args.project).resolve()
    state = load(p)
    summary = [f"# Model-agnostic handoff: {state['name']}", "", f"Framework: {state['framework_version']}",
               f"Generated: {now()}", "", "## Original idea", state["idea"], "",
               "## State (verify actual artifacts before acting)", ""]
    for t in state["tasks"]:
        summary.append(f"- {t['id']} **{t['status']}** {t['title']}; outputs: {', '.join(t['outputs'])}")
    from . import orchestrator as orch
    with orch.db(p) as conn:
        active = orch.list_tasks(conn)
        if active:
            summary.extend(["", "## v0.2 execution tasks (transactional state)", ""])
            for item in active:
                summary.append(f"- {item['id']} **{item['status']}** [{item['role']} / {item['skill']}]; acceptance: {item['acceptance']}; dependencies: {', '.join(item['dependencies']) or 'none'}")
                recent = conn.execute("SELECT id,profile,status,workspace,log_path FROM runs WHERE task_id=? ORDER BY started_at DESC LIMIT 1", (item['id'],)).fetchone()
                if recent:
                    summary.append(f"  - Last run: {recent['id']} ({recent['profile']}, {recent['status']}); workspace: {recent['workspace']}; log: {recent['log_path']}")
    from .memory import sync, brief
    sync(p)
    summary.extend(["", brief(p)])
    summary.extend(["", "## Instructions for successor agent", "1. Read AGENTS.md and local policy files.",
                    "2. Verify repository HEAD, current branch, and the real files; do not trust this handoff alone.",
                    "3. Continue current or next eligible task; do not bypass approvals.",
                    "4. Cite evidence or say what has not been verified.", ""])
    out = p / ".uasef" / "handoff.md"
    out.write_text("\n".join(summary), encoding="utf-8")
    print(f"Wrote {out}")


def feature(args):
    p = Path(args.project).resolve()
    load(p)
    if not SLUG_RE.fullmatch(args.slug):
        raise ValueError("Feature slug must be kebab-case.")
    base = p / "specs" / "features" / args.slug
    if base.exists():
        raise ValueError("Feature exists; refusing to overwrite.")
    base.mkdir(parents=True)
    for name in ("proposal.md", "requirements.md", "design.md", "tasks.md", "verification.md"):
        (base / name).write_text(f"# {args.slug}: {name[:-3].replace('-', ' ').title()}\n\nTODO: Define scope, evidence, and criteria before implementation.\n", encoding="utf-8")
    print(f"Feature package created: {base}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="uasef", description="Portable AI engineering inception framework (local task state)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="Initialize a project without overwriting existing files")
    p.add_argument("path", nargs="?", default="."); p.add_argument("--name"); p.add_argument("--idea")
    p.add_argument("--interactive", "-i", action="store_true", help="Ask questions and review answers before creating files")
    p.add_argument("--draft", metavar="FILE", help="Save or resume an interactive setup draft outside the project")
    p.add_argument("--git-hooks", action="store_true", help="Copy optional Lefthook/Cocogitto configuration; never install hooks")
    p.add_argument("--existing", action="store_true", help="Allow an existing nonempty project; never overwrite")
    p.add_argument("--delivery", choices=("github",), help="Install an opt-in GitHub verification workflow and policy")
    p.add_argument("--adapter", choices=("codex", "claude", "copilot", "opencode", "all"), default="all")
    p.add_argument("--harness", choices=("codex",), help="Install Codex CLI runner profiles for explicit dispatch")
    p.set_defaults(func=init)
    for command, func in (("status",status),("next",next_tasks),("validate",validate),("handoff",handoff)):
        q = sub.add_parser(command)
        q.add_argument("--project", default=".")
        q.set_defaults(func=func)
    for command, func in (("start",start),("complete",complete),("approve",approve)):
        q = sub.add_parser(command); q.add_argument("id")
        q.add_argument("--project", default=".")
        if command == "complete": q.add_argument("--evidence", action="append")
        if command == "approve": q.add_argument("--note", required=True)
        q.set_defaults(func=func)
    q = sub.add_parser("upgrade", help="Install framework files and memory without overwriting customizations")
    q.add_argument("--delivery", choices=("github",), help="Install missing GitHub verification files")
    q.add_argument("--git-hooks", action="store_true", help="Copy missing Lefthook configuration without replacing existing files")
    q.add_argument("--project", default=".")
    q.add_argument("--adapter", choices=("codex","claude","copilot","opencode","all"), default="all")
    q.set_defaults(func=upgrade)
    q = sub.add_parser("feature", help="Start a feature specification package")
    q.add_argument("slug"); q.add_argument("--project", default=".")
    q.set_defaults(func=feature)
    from .agent_cli import attach
    from .session_cli import attach as attach_sessions
    from .memory_cli import attach as attach_memory
    attach(sub)
    from . import builder
    builder.attach(sub)
    attach_sessions(sub)
    attach_memory(sub)
    from .backup import attach as attach_backup
    attach_backup(sub)
    from .verification import attach as attach_verification
    attach_verification(sub)
    from .release import attach as attach_release
    attach_release(sub)
    instruction_resources.attach(sub)
    from .web_quality import attach as attach_web_quality
    attach_web_quality(sub)
    from .doctor import run as doctor
    q = sub.add_parser("doctor", help="Read-only setup and project diagnostics")
    q.add_argument("--project", default=".")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=doctor)
    q.add_argument("--auth", action="store_true", help="Inspect OpenCode auth configuration without printing credentials")
    q.add_argument("--live", action="store_true", help="Send a minimal OpenCode model probe; may incur provider charges")
    q.add_argument("--model", help="Explicit provider/model for the live probe")
    q.add_argument("--timeout", type=int, default=60, help="Agent probe timeout in seconds (1-300)")
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
        return int(result) if result is not None else 0
    except (ValueError, OSError, RuntimeError, json.JSONDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
