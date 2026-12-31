#!/usr/bin/env python3
"""Unit tests for the controlled COPR release and changed-package policy."""

import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_CLI = REPO_ROOT / "bin" / "build_policy.py"

sys.path.insert(0, str(REPO_ROOT / "bin"))
import build_policy  # noqa: E402


class ChangedPackagesTests(unittest.TestCase):
    def test_exact_spec_mappings(self):
        cases = {
            "opencode.spec": {"opencode"},
            "opencode1.spec": {"opencode1"},
            "greywall.spec": {"greywall"},
            "greyproxy.spec": {"greyproxy"},
            "sources/greyproxy.service": {"greyproxy"},
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(build_policy.changed_packages([path]), expected)

    def test_shared_opencode_sources_select_both_streams(self):
        shared = (
            "sources/opencode.te",
            "sources/opencode.fc",
            "sources/opencode-launch",
            "sources/opencode-sandbox.sh",
        )
        for path in shared:
            with self.subTest(path=path):
                self.assertEqual(
                    build_policy.changed_packages([path]),
                    {"opencode", "opencode1"},
                )

    def test_ignored_paths_select_nothing(self):
        paths = [
            "README.md",
            "README-copr.md",
            ".github/workflows/copr-ci.yml",
            "docs/superpowers/plans/example.md",
            "unknown.txt",
            "sources/unknown-source",
            "bin/build_policy.py",
        ]
        self.assertEqual(build_policy.changed_packages(paths), set())

    def test_one_merge_selects_multiple_packages(self):
        paths = [
            "opencode.spec",
            "greywall.spec",
            "sources/greyproxy.service",
            "README.md",
        ]
        self.assertEqual(
            build_policy.changed_packages(paths),
            {"opencode", "greywall", "greyproxy"},
        )


class PlanBuildTests(unittest.TestCase):
    def test_new_upstream_version_starts_at_release_one(self):
        plan = build_policy.plan_build(
            upstream="2.7.1",
            latest_nvr="2.7.0-2.fc44",
            package_changed=False,
            force=False,
        )
        self.assertEqual(plan, {"build": True, "version": "2.7.1", "release": 1})

    def test_numeric_version_comparison(self):
        plan = build_policy.plan_build(
            upstream="2.10.0",
            latest_nvr="2.9.9-2.fc44",
            package_changed=False,
            force=False,
        )
        self.assertEqual(plan, {"build": True, "version": "2.10.0", "release": 1})

    def test_changed_same_version_increments_release(self):
        plan = build_policy.plan_build(
            upstream="2.7.0",
            latest_nvr="2.7.0-2.fc44",
            package_changed=True,
            force=False,
        )
        self.assertEqual(plan, {"build": True, "version": "2.7.0", "release": 3})

    def test_unchanged_scheduled_build_is_skipped(self):
        plan = build_policy.plan_build(
            upstream="2.7.0",
            latest_nvr="2.7.0-2.fc44",
            package_changed=False,
            force=False,
        )
        self.assertEqual(plan, {"build": False, "version": "", "release": 0})

    def test_forced_unchanged_build_reuses_current_release(self):
        plan = build_policy.plan_build(
            upstream="2.7.0",
            latest_nvr="2.7.0-2.fc44",
            package_changed=False,
            force=True,
        )
        self.assertEqual(plan, {"build": True, "version": "2.7.0", "release": 2})

    def test_first_build_without_latest_nvr_starts_at_release_one(self):
        plan = build_policy.plan_build(
            upstream="1.0.0",
            latest_nvr="",
            package_changed=False,
            force=False,
        )
        self.assertEqual(plan, {"build": True, "version": "1.0.0", "release": 1})

    def test_nvr_without_dist_suffix_is_accepted(self):
        plan = build_policy.plan_build(
            upstream="2.7.0",
            latest_nvr="2.7.0-2",
            package_changed=True,
            force=False,
        )
        self.assertEqual(plan, {"build": True, "version": "2.7.0", "release": 3})

    def test_empty_upstream_skips_build(self):
        for force in (False, True):
            with self.subTest(force=force):
                plan = build_policy.plan_build(
                    upstream="",
                    latest_nvr="2.7.0-2.fc44",
                    package_changed=True,
                    force=force,
                )
                self.assertEqual(plan, {"build": False, "version": "", "release": 0})

    def test_malformed_latest_nvr_raises_clear_value_error(self):
        for nvr in ("2.7.0", "2.7.0-", "2.7.0-abc.fc44"):
            with self.subTest(nvr=nvr):
                with self.assertRaises(ValueError) as raised:
                    build_policy.plan_build(
                        upstream="2.7.0",
                        latest_nvr=nvr,
                        package_changed=False,
                        force=False,
                    )
                self.assertIn("latest NVR", str(raised.exception))


class CliTests(unittest.TestCase):
    def run_cli(self, *args, stdin=""):
        return subprocess.run(
            [sys.executable, str(POLICY_CLI), *args],
            input=stdin,
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def test_changed_cli_prints_selected_packages(self):
        proc = self.run_cli(
            "changed",
            stdin="\n".join(
                [
                    "sources/opencode.te",
                    "greyproxy.spec",
                    "README.md",
                    "opencode.spec",
                ]
            )
            + "\n",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout.splitlines(),
            ["greyproxy", "opencode", "opencode1"],
        )

    def test_plan_cli_emits_github_env_lines(self):
        proc = self.run_cli(
            "plan",
            "--upstream", "2.7.1",
            "--latest-nvr", "2.7.0-2.fc44",
            "--package-changed", "false",
            "--force", "false",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout,
            "build=true\nversion=2.7.1\nrelease=1\n",
        )

    def test_plan_cli_parses_false_without_truthiness(self):
        proc = self.run_cli(
            "plan",
            "--upstream", "2.7.0",
            "--latest-nvr", "2.7.0-2.fc44",
            "--package-changed", "false",
            "--force", "false",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout,
            "build=false\nversion=\nrelease=0\n",
        )

    def test_plan_cli_rejects_invalid_boolean(self):
        proc = self.run_cli(
            "plan",
            "--upstream", "2.7.0",
            "--latest-nvr", "2.7.0-2.fc44",
            "--package-changed", "maybe",
            "--force", "false",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("true", proc.stderr)
        self.assertIn("false", proc.stderr)


if __name__ == "__main__":
    unittest.main()
