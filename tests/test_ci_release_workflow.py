#!/usr/bin/env python3
"""Contract tests for controlled-release integration in copr-ci.yml."""

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "copr-ci.yml"

BUILD_JOBS = {
    "opencode": {
        "job": "BuildOpencode",
        "spec_env": "OPENCODE_SPEC",
        "upstream_output": "OPENCODE_V2_VERSION",
    },
    "opencode1": {
        "job": "BuildOpencode1",
        "spec_env": "OPENCODE1_SPEC",
        "upstream_output": "OPENCODE_V1_VERSION",
    },
    "greywall": {
        "job": "BuildGreywall",
        "spec_env": "GREYWALL_SPEC",
        "upstream_output": "GREYWALL_VERSION",
    },
    "greyproxy": {
        "job": "BuildGreyproxy",
        "spec_env": "GREYPROXY_SPEC",
        "upstream_output": "GREYPROXY_VERSION",
    },
}


def workflow_text():
    return WORKFLOW_PATH.read_text()


def job_block(text, job_name):
    lines = text.splitlines()
    marker = f"  {job_name}:"
    try:
        start = lines.index(marker)
    except ValueError:
        raise AssertionError(f"job {job_name!r} not found") from None
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() and len(line) - len(line.lstrip(" ")) < 4:
            break
        end += 1
    return "\n".join(lines[start:end])


def steps_in(job_text):
    steps = []
    current = None
    for line in job_text.splitlines():
        if line.startswith("      - name:"):
            if current is not None:
                steps.append("\n".join(current))
            current = [line]
        elif current is not None:
            current.append(line)
    if current is not None:
        steps.append("\n".join(current))
    return steps


def step_named(job_text, name):
    for step in steps_in(job_text):
        if step.splitlines()[0].strip() == f"- name: {name}":
            return step
    raise AssertionError(f"step {name!r} not found")


class TriggerTests(unittest.TestCase):
    def test_push_to_main_trigger(self):
        lines = workflow_text().splitlines()
        start = lines.index("on:")
        trigger_lines = []
        for line in lines[start + 1:]:
            if line.strip() and not line.startswith(" "):
                break
            trigger_lines.append(line)
        trigger = "\n".join(trigger_lines)

        push_match = re.search(
            r"(?m)^  push:\n((?:    .*\n?)*)", trigger
        )
        self.assertIsNotNone(push_match, "missing push trigger")
        self.assertRegex(
            push_match.group(1),
            r"branches:\s*(?:\[[^\]]*\bmain\b[^\]]*\]|(?:\n\s+- main))",
        )

    def test_detection_checkout_has_full_history(self):
        job = job_block(workflow_text(), "DetectPackageChanges")
        checkout = step_named(job, "Checkout repository")
        self.assertIn("actions/checkout", checkout)
        self.assertRegex(checkout, r"fetch-depth:\s*0")


class DetectPackageChangesTests(unittest.TestCase):
    def setUp(self):
        self.job = job_block(workflow_text(), "DetectPackageChanges")

    def test_exposes_four_package_outputs(self):
        for package in BUILD_JOBS:
            with self.subTest(package=package):
                self.assertRegex(
                    self.job,
                    rf"(?m)^      {package}:\s*\$\{{\{{\s*"
                    rf"steps\.detect\.outputs\.{package}\s*\}}\}}$",
                )

    def test_defaults_all_packages_to_false_off_push(self):
        step = step_named(self.job, "Detect changed packages")
        self.assertIn("github.event_name", step)
        for package in BUILD_JOBS:
            with self.subTest(package=package):
                self.assertRegex(
                    step,
                    rf"(?m)^\s+{package.upper()}=false\s*$",
                )
        self.assertRegex(step, r'if \[ "\$EVENT_NAME" = "push" \]')

    def test_uses_full_pushed_range_with_changed_cli(self):
        step = step_named(self.job, "Detect changed packages")
        self.assertIn("github.event.before", step)
        self.assertIn("github.sha", step)
        self.assertRegex(
            step,
            r'git diff --name-only "\$BEFORE_SHA" "\$CURRENT_SHA"',
        )
        self.assertIn("bin/build_policy.py changed", step)
        self.assertNotIn("HEAD~1", step)

    def test_writes_each_output_to_github_output(self):
        step = step_named(self.job, "Detect changed packages")
        for package in BUILD_JOBS:
            with self.subTest(package=package):
                self.assertRegex(
                    step,
                    rf'(?m)^\s*echo "{package}=\${package.upper()}"\s+'
                    r'>> "\$GITHUB_OUTPUT"$',
                )


class BuildJobPolicyTests(unittest.TestCase):
    def setUp(self):
        text = workflow_text()
        self.jobs = {
            package: job_block(text, config["job"])
            for package, config in BUILD_JOBS.items()
        }

    def test_build_jobs_depend_on_detection_and_get_only_own_output(self):
        for package, config in BUILD_JOBS.items():
            job = self.jobs[package]
            with self.subTest(package=package):
                needs_match = re.search(
                    r"(?ms)^    needs:\n((?:      - .+\n)+)", job
                )
                self.assertIsNotNone(needs_match)
                needs = set(re.findall(r"- (.+)", needs_match.group(1)))
                self.assertIn("GetLatestVersions", needs)
                self.assertIn("DetectPackageChanges", needs)
                self.assertIn(
                    f"needs.DetectPackageChanges.outputs.{package}", job
                )
                for other in BUILD_JOBS:
                    if other != package:
                        self.assertNotRegex(
                            job,
                            rf"needs\.DetectPackageChanges\.outputs\."
                            rf"{re.escape(other)}\b",
                        )

    def test_per_package_non_cancelling_concurrency(self):
        groups = {}
        for package, job in self.jobs.items():
            with self.subTest(package=package):
                match = re.search(
                    r"(?ms)^    concurrency:\n((?:      .+\n)+)", job
                )
                self.assertIsNotNone(match, "missing job concurrency")
                block = match.group(1)
                self.assertRegex(block, r"cancel-in-progress:\s*false")
                group_match = re.search(r"group:\s*(.+)", block)
                self.assertIsNotNone(group_match)
                group = group_match.group(1).strip()
                self.assertIn(package, group)
                groups[package] = group
        self.assertEqual(len(groups), len(set(groups.values())))

    def test_policy_invocation_uses_upstream_raw_nvr_changed_and_force(self):
        for package, config in BUILD_JOBS.items():
            job = self.jobs[package]
            step = step_named(job, "Compare upstream version with COPR")
            with self.subTest(package=package):
                self.assertIn("python3 bin/build_policy.py plan", step)
                self.assertIn(
                    f"needs.GetLatestVersions.outputs."
                    f"{config['upstream_output']}",
                    step,
                )
                self.assertIn('--upstream "$UPSTREAM"', step)
                self.assertIn("--latest-nvr", step)
                self.assertIn("source_package", step)
                self.assertIn("COPR_VERSION", step)
                self.assertNotIn("${COPR_VERSION%-*}", step)
                self.assertIn("--package-changed", step)
                self.assertIn(
                    f"needs.DetectPackageChanges.outputs.{package}", step
                )
                self.assertIn(
                    "github.event.inputs.force_rebuild", step
                )
                self.assertRegex(
                    step,
                    r'\[ "\$FORCE" = "true" \] \|\| FORCE=false',
                )
                self.assertIn('--force "$FORCE"', step)
                for key in ("BUILD=", "BUILD_VERSION=", "BUILD_RELEASE="):
                    self.assertIn(key, step)
                self.assertIn("GITHUB_ENV", step)

    def test_build_steps_use_policy_build_and_patch_before_srpm(self):
        for package, config in BUILD_JOBS.items():
            job = self.jobs[package]
            steps = steps_in(job)
            with self.subTest(package=package):
                patch_indices = [
                    i
                    for i, step in enumerate(steps)
                    if "sed -i" in step
                    and "Version:" in step
                    and "Release:" in step
                ]
                self.assertEqual(len(patch_indices), 1)
                patch_index = patch_indices[0]
                patch = steps[patch_index]

                trigger_indices = [
                    i for i, step in enumerate(steps) if "rpmbuild -bs" in step
                ]
                self.assertEqual(len(trigger_indices), 1)
                trigger_index = trigger_indices[0]
                trigger = steps[trigger_index]

                self.assertLess(patch_index, trigger_index)
                for step in (patch, trigger):
                    self.assertRegex(
                        step,
                        r"(?m)^        if:\s*env\.BUILD == 'true'\s*$",
                    )
                self.assertIn("env.BUILD_VERSION", patch)
                self.assertIn("env.BUILD_RELEASE", patch)
                self.assertIn("%{?dist}", patch)
                self.assertIn(config["spec_env"], patch)
                self.assertIn("s/^Version:.*/Version:", patch)
                self.assertIn("s/^Release:.*/Release:", patch)
                self.assertIn("env.BUILD_VERSION", trigger)

    def test_old_start_build_conditions_removed(self):
        text = workflow_text()
        self.assertNotIn("START_BUILD", text)
        for old_name in (
            "OPENCODE_BUILD_VERSION",
            "OPENCODE_V1_BUILD_VERSION",
            "GREYWALL_BUILD_VERSION",
            "GREYPROXY_BUILD_VERSION",
        ):
            with self.subTest(old_name=old_name):
                self.assertNotIn(old_name, text)


class ReadmeUpdateTests(unittest.TestCase):
    def test_readme_update_has_no_package_build_side_effects(self):
        job = job_block(workflow_text(), "GetLatestVersions")
        step = step_named(job, "Update README badges and version table")
        for forbidden in (
            "build_policy",
            "spectool",
            "rpmbuild",
            "copr-cli",
            "BUILD",
            ".spec",
            "sources/",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, step)
        self.assertIn("git add README.md", step)
        self.assertNotRegex(step, r"git add\s+(?:-A|\.|--all)")


if __name__ == "__main__":
    unittest.main()
