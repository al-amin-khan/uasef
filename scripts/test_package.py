"""Build sdist -> wheel, install into a clean venv and exercise packaged resources."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def run(argv, cwd, env, input_text=None):
    result = subprocess.run([str(x) for x in argv], cwd=cwd, env=env,
                            capture_output=True, encoding="utf-8", errors="replace", input=input_text)
    if result.returncode:
        raise RuntimeError(f"Command failed: {argv}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def main():
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    with tempfile.TemporaryDirectory(prefix="uasef-package-") as temporary:
        base = Path(temporary)
        dist = base / "dist"
        # build's default flow creates an sdist, then builds its wheel from that sdist.
        run([sys.executable, "-m", "build", "--outdir", dist, ROOT], base, env)
        wheel, = dist.glob("*.whl")
        with zipfile.ZipFile(wheel) as archive:
            for directory in ("agents", "skills", "policies", "templates", "workflows", "schemas"):
                for source in (ROOT / directory).rglob("*"):
                    if source.is_file() and source.suffix in (".md", ".json", ".yaml", ".yml"):
                        name = "uasef/_resources/" + source.relative_to(ROOT).as_posix()
                        assert archive.read(name) == source.read_bytes(), name
            for name in ("framework.json", "lefthook.yml", "docs/VERIFIED-DELIVERY-MILESTONE.md", "docs/VERIFIED-DELIVERY-PROGRESS.md"):
                assert archive.read("uasef/_resources/" + name) == (ROOT / name).read_bytes()
        environment = base / "environment"
        venv.EnvBuilder(with_pip=True).create(environment)
        binaries = environment / ("Scripts" if os.name == "nt" else "bin")
        python = binaries / ("python.exe" if os.name == "nt" else "python")
        cli = binaries / ("uasef.exe" if os.name == "nt" else "uasef")
        run([python, "-m", "pip", "install", "--no-index", "--no-deps", wheel], base, env)
        expected = json.loads((ROOT / "framework.json").read_text(encoding="utf-8"))["version"]
        versions = run([python, "-I", "-c",
                        "from importlib.metadata import version; import uasef, uasef.cli; "
                        "print(version('uasef'), uasef.__version__, uasef.cli.VERSION)"], base, env)
        assert versions.split() == [expected] * 3, versions
        resource_root = Path(run([python, "-I", "-c", "from uasef.cli import framework_root; print(framework_root())"], base, env).strip())
        assert resource_root.resolve().is_relative_to(environment.resolve()), resource_root
        assert resource_root.name == "_resources"
        project = base / "project with spaces"
        run([cli, "init", project, "--git-hooks", "--delivery", "github", "--idea", "Verify standalone packaging"], base, env)
        preset_workflow = project / ".github/workflows/uasef-verification.yml"
        preset_policy = project / ".uasef/verification-policy.json"
        assert preset_workflow.is_file()
        assert json.loads(preset_policy.read_bytes())["required"] is True
        run(["git", "init"], project, env)
        run(["git", "add", "."], project, env)
        run(["git", "-c", "user.name=Package Test", "-c", "user.email=package@example.test",
             "commit", "-m", "Save generated project"], project, env)
        # Exercise the installed wheel in the same environment as the named command.
        preset_env = {**env, "PATH": str(binaries) + os.pathsep + env["PATH"]}
        run([cli, "validate"], project, preset_env)
        passing = json.loads(run([cli, "verification", "ci"], project, preset_env))
        assert passing["passed"] and passing["checks"][0]["name"] == "uasef-project-validate"
        original_policy = preset_policy.read_bytes()
        preset_policy.write_text(json.dumps({"required": True, "checks": {
            "intentional-failure": {"argv": [str(python), "-c", "raise SystemExit(7)"]}
        }}), encoding="utf-8")
        run(["git", "add", "."], project, env)
        run(["git", "-c", "user.name=Package Test", "-c", "user.email=package@example.test",
             "commit", "-m", "Exercise deliberate failure"], project, env)
        failed = subprocess.run([str(cli), "verification", "ci"], cwd=project, env=preset_env,
                                capture_output=True, text=True)
        assert failed.returncode == 1 and json.loads(failed.stdout)["checks"][0]["exit_code"] == 7
        preset_policy.write_bytes(original_policy)
        assert list((project / ".agents" / "skills").glob("*/SKILL.md"))
        assert list((project / ".uasef" / "roles").glob("*.md"))
        assert (project / "lefthook.yml").is_file()
        assert (project / ".uasef/workflows/production-release.md").is_file()
        assert (project / "docs/02-design/previews/README.md").is_file()
        guided = base / "guided project"
        answers = ["", "", "Check guided installation"] + [""] * 7 + ["create"]
        run([cli, "init", guided, "--interactive"], base, env, "\n".join(answers) + "\n")
        assert "Check guided installation" in (guided / "docs/00-inception/idea-brief.md").read_text(encoding="utf-8")
        workflow = project / ".uasef/workflows/production-release.md"
        workflow.write_text("Owner release procedure\n", encoding="utf-8")
        charter = project / "AGENTS.md"
        charter.write_text("Owner customization\n", encoding="utf-8")
        preset_workflow.write_text("# Owner workflow\n", encoding="utf-8")
        run([cli, "upgrade", "--git-hooks", "--delivery", "github"], project, env)
        assert preset_workflow.read_text() == "# Owner workflow\n"
        assert preset_policy.read_bytes() == original_policy
        assert charter.read_text() == "Owner customization\n"
        assert workflow.read_text() == "Owner release procedure\n"
        report = json.loads(run([cli, "doctor", "--json"], project, env))
        assert report["healthy"], report
        assert "Verify standalone packaging" in run([cli, "memory", "brief"], project, env)
        run([cli, "memory", "validate"], project, env)
        run([cli, "memory", "timeline"], project, env)
        run([cli, "memory", "conflicts"], project, env)
        run([cli, "memory", "search", "standalone"], project, env)
        archive = base / "state.zip"
        run([cli, "backup", archive], project, env)
        restored = base / "restored"
        run([cli, "restore", archive, restored], base, env)
        run([cli, "upgrade"], restored, env)
        assert "Verify standalone packaging" in run([cli, "memory", "brief"], restored, env)
        run([python, "-I", "-m", "uasef", "--help"], base, env)
        print("PASS: sdist-built wheel, exact resource bytes, isolated install, init, upgrade, doctor and memory")


if __name__ == "__main__":
    main()
