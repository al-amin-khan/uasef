import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

from scripts import audit_github_branch_protection as audit


APP_ID = 15368


class BranchGovernanceTests(unittest.TestCase):
    def protection(self):
        return {
            "required_status_checks": {"strict": True, "checks": [
                {"context": "application-verification", "app_id": APP_ID},
                {"context": "framework-verification", "app_id": APP_ID},
            ]},
            "required_pull_request_reviews": {
                "required_approving_review_count": 0,
                "bypass_pull_request_allowances": {"users": [], "teams": [], "apps": []},
            },
            "enforce_admins": {"enabled": True},
            "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False},
        }

    def run_audit(self, *responses, extra=()):
        completed = []
        for code, body in responses:
            if code:
                completed.append(subprocess.CalledProcessError(code, "gh api", json.dumps(body), "private diagnostic"))
            else:
                completed.append(subprocess.CompletedProcess([], code, json.dumps(body)))
        output = io.StringIO()
        with patch.object(audit.subprocess, "run", side_effect=completed) as runner:
            with contextlib.redirect_stdout(output):
                status = audit.main(["--repo", "owner/repo", "--branch", "release/v1", "--app-id", str(APP_ID), *extra])
        return status, json.loads(output.getvalue()), runner.call_args_list

    def test_passing_solo_maintainer_policy_uses_read_only_requests(self):
        status, report, calls = self.run_audit((0, {"protected": True}), (0, self.protection()))
        self.assertEqual(status, 0)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["violations"], [])
        self.assertEqual([call.args[0] for call in calls], [
            ["gh", "api", "--hostname", "github.com", "--method", "GET", "repos/owner/repo/branches/release%2Fv1"],
            ["gh", "api", "--hostname", "github.com", "--method", "GET", "repos/owner/repo/branches/release%2Fv1/protection"],
        ])

    def test_unprotected_branch_is_a_failed_policy_without_a_second_request(self):
        status, report, calls = self.run_audit((0, {"protected": False}))
        self.assertEqual(status, 1)
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("unprotected", report["violations"][0])
        self.assertEqual(len(calls), 1)

    def test_wrong_check_source_and_merge_bypasses_are_reported(self):
        policy = self.protection()
        policy["required_status_checks"] = {"strict": False, "contexts": ["framework-verification"],
                                            "checks": [{"context": "application-verification", "app_id": None}]}
        policy["enforce_admins"]["enabled"] = False
        policy["allow_force_pushes"]["enabled"] = True
        policy["allow_deletions"]["enabled"] = True
        policy["required_pull_request_reviews"]["bypass_pull_request_allowances"]["apps"] = [{"id": 42}]
        status, report, _ = self.run_audit((0, {"protected": True}), (0, policy), extra=("--min-reviews", "1"))
        self.assertEqual(status, 1)
        violations = " ".join(report["violations"])
        for expected in ("up to date", "application-verification", "framework-verification", "administrators",
                         "force pushes", "deletions", "bypass", "1 approving review"):
            self.assertIn(expected, violations)

    def test_unreadable_protection_is_unverified_without_printing_api_output(self):
        status, report, _ = self.run_audit((0, {"protected": True}), (1, {"message": "private diagnostic"}))
        self.assertEqual(status, 2)
        self.assertEqual(report["status"], "UNVERIFIED")
        self.assertNotIn("private diagnostic", json.dumps(report))
