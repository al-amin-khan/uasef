"""Audit classic GitHub.com branch protection for the UASEF delivery checks."""

import argparse
import json
import re
import subprocess
from urllib.parse import quote


REQUIRED_CHECKS = ("application-verification", "framework-verification")


def api_get(endpoint):
    try:
        result = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint],
            capture_output=True, encoding="utf-8", timeout=30, check=True,
        )
        data = json.loads(result.stdout)
        if isinstance(data, dict):
            return data
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def object_field(data, name):
    value = data.get(name)
    return value if isinstance(value, dict) else {}


def violations(protection, app_id, min_reviews):
    problems = []
    status_checks = object_field(protection, "required_status_checks")
    if status_checks.get("strict") is not True:
        problems.append("Require pull request branches to be up to date before merging")
    checks = status_checks.get("checks")
    if not isinstance(checks, list):
        checks = []
    for name in REQUIRED_CHECKS:
        sources = [check.get("app_id") for check in checks
                   if isinstance(check, dict) and check.get("context") == name]
        if not sources or any(type(source) is not int or source != app_id for source in sources):
            problems.append(f"Require {name} from GitHub App {app_id}")

    reviews = object_field(protection, "required_pull_request_reviews")
    count = reviews.get("required_approving_review_count")
    if type(count) is not int or not min_reviews <= count <= 6:
        problems.append(f"Require pull requests with at least {min_reviews} approving review(s)")
    allowances = reviews.get("bypass_pull_request_allowances", {})
    if not isinstance(allowances, dict) or any(allowances.get(kind, []) != [] for kind in ("users", "teams", "apps")):
        problems.append("Remove pull request bypass allowances")

    for field, expected, message in (
        ("enforce_admins", True, "Enforce branch protection for administrators"),
        ("allow_force_pushes", False, "Disable force pushes"),
        ("allow_deletions", False, "Disable branch deletions"),
    ):
        if object_field(protection, field).get("enabled") is not expected:
            problems.append(message)
    return problems


def audit(repo, branch, app_id, min_reviews):
    endpoint = f"repos/{repo}/branches/{quote(branch, safe='')}"
    metadata = api_get(endpoint)
    if metadata is None or type(metadata.get("protected")) is not bool:
        return "UNVERIFIED", ["Could not read branch metadata. Check the repository, branch, and gh authentication"]
    if not metadata["protected"]:
        return "FAIL", ["GitHub reports that this branch is unprotected"]
    protection = api_get(f"{endpoint}/protection")
    if protection is None:
        return "UNVERIFIED", ["Could not read classic branch protection. Verify Administration read access and the protection type"]
    problems = violations(protection, app_id, min_reviews)
    return ("FAIL" if problems else "PASS"), problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="GitHub repository in owner/name form")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--app-id", required=True, type=int, help="Trusted GitHub App ID from a successful check run")
    parser.add_argument("--min-reviews", type=int, choices=range(7), default=0)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", args.repo) or args.repo.split("/")[1] in {".", ".."}:
        parser.error("--repo must be a GitHub owner/name")
    if not args.branch or args.branch in {".", ".."} or args.app_id < 1:
        parser.error("Provide a branch name and a positive GitHub App ID")

    status, problems = audit(args.repo, args.branch, args.app_id, args.min_reviews)
    print(json.dumps({"schema_version": 1, "kind": "github_classic_branch_protection", "repository": args.repo,
                      "branch": args.branch, "required_checks": REQUIRED_CHECKS, "expected_app_id": args.app_id,
                      "min_reviews": args.min_reviews, "status": status, "violations": problems}, indent=2))
    return {"PASS": 0, "FAIL": 1, "UNVERIFIED": 2}[status]


if __name__ == "__main__":
    raise SystemExit(main())
