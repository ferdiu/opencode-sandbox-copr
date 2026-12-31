#!/usr/bin/env python3
"""Regression tests for RPM alternatives scriptlets in opencode specs.

Verifies that:
- upgrades preserve admin alternatives selection, while fresh installs
  default to the launcher via a single `--set` guarded by an initial-install
  `[ "$1" -eq 1 ]` check (unconditional `--set` resets admin choices),
- all three alternatives registrations live in the main package %post,
- all three removals live in the main package %postun under an uninstall guard,
- the SELinux subpackage scriptlets only handle SELinux policy,
- the main package declares the scriptlet dependency on `alternatives`.

Uses `rpmspec -P` to expand the actual spec scriptlets, with a small source
fallback parser if rpmspec is unavailable.
"""

import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SPECS = ("opencode.spec", "opencode1.spec")

SECTION_RE = re.compile(
    r"^%(?:package|description|prep|build|install|check|clean|files|changelog"
    r"|pre|post|preun|postun|pretrans|posttrans|verifyscript|generate_buildrequires)"
    r"(?:\s+.*)?$"
)
SCRIPTLET_RE = re.compile(r"^%(pre|post|preun|postun|pretrans|posttrans)(?:\s+(.*))?$")

EXPECTED_CANDIDATES = {
    "opencode.spec": (
        "/usr/libexec/opencode/opencode-launch",
        "/usr/libexec/opencode/opencode",
        "/usr/libexec/opencode/opencode-baseline",
    ),
    "opencode1.spec": (
        "/usr/libexec/opencode1/opencode-launch",
        "/usr/libexec/opencode1/opencode",
        "/usr/libexec/opencode1/opencode-baseline",
    ),
}


def expanded_spec(spec_path: Path) -> str:
    """Return macro-expanded spec via rpmspec -P, or raw source as fallback."""
    if shutil.which("rpmspec"):
        proc = subprocess.run(
            ["rpmspec", "-P", str(spec_path)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return proc.stdout
    # Minimal fallback for environments without rpmspec.
    raw = spec_path.read_text()
    return raw.replace("%{_libexecdir}", "/usr/libexec")


def split_sections(spec_text: str):
    """Split an expanded spec into scriptlet sections and the preamble.

    Returns (preamble, scriptlets) where scriptlets maps
    (tag, subpackage_or_None) -> body. Only the first occurrence is kept.
    """
    preamble_lines = []
    scriptlets = {}
    current_key = None
    current_lines = []
    in_preamble = True

    def flush():
        nonlocal current_key, current_lines
        if current_key is not None:
            scriptlets[current_key] = "\n".join(current_lines)
        current_key = None
        current_lines = []

    for line in spec_text.splitlines():
        scriptlet = SCRIPTLET_RE.match(line)
        if scriptlet:
            flush()
            in_preamble = False
            tag = scriptlet.group(1)
            subpackage = (scriptlet.group(2) or "").strip() or None
            current_key = (tag, subpackage)
            continue
        if SECTION_RE.match(line):
            flush()
            in_preamble = False
            continue
        if current_key is not None:
            current_lines.append(line)
        elif in_preamble:
            preamble_lines.append(line)

    flush()
    return "\n".join(preamble_lines), scriptlets


def normalize_continuations(text: str) -> str:
    return re.sub(r"\\\s*\n", " ", text)


INITIAL_INSTALL_GUARD_RE = re.compile(
    r'^if\s+\[\s*"\$1"\s+-eq\s+1\s*\]\s*;\s*then\b'
)
ALTERNATIVES_SET_RE = re.compile(r"update-alternatives\s+--set\b")


def classify_alternatives_set_calls(text: str):
    """Split --set calls into initial-install-guarded and unguarded ones."""
    guarded = []
    unguarded = []
    if_stack = []
    for line in normalize_continuations(text).splitlines():
        stripped = line.strip()
        if re.match(r"^if\b", stripped):
            if_stack.append(stripped)
        elif re.match(r"^fi\b", stripped):
            if if_stack:
                if_stack.pop()
        if ALTERNATIVES_SET_RE.search(stripped):
            if any(INITIAL_INSTALL_GUARD_RE.search(frame) for frame in if_stack):
                guarded.append(stripped)
            else:
                unguarded.append(stripped)
    return guarded, unguarded


class AlternativesPackagingTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.specs = {}
        for name in SPECS:
            spec_path = REPO_ROOT / name
            raw = spec_path.read_text()
            expanded = expanded_spec(spec_path)
            preamble, scriptlets = split_sections(expanded)
            cls.specs[name] = {
                "raw": raw,
                "expanded": expanded,
                "preamble": preamble,
                "scriptlets": scriptlets,
            }

    def body(self, spec_name: str, tag: str, subpackage=None) -> str:
        return self.specs[spec_name]["scriptlets"].get((tag, subpackage), "")

    def test_upgrades_preserve_admin_selection_and_fresh_install_defaults_to_launcher(self):
        for name in SPECS:
            with self.subTest(spec=name):
                guarded = []
                unguarded = []
                for (tag, subpackage), text in self.specs[name]["scriptlets"].items():
                    g, u = classify_alternatives_set_calls(text)
                    guarded.extend(((tag, subpackage), call) for call in g)
                    unguarded.extend(((tag, subpackage), call) for call in u)

                self.assertEqual(
                    unguarded,
                    [],
                    "every --set must be guarded by an initial-install [ \"$1\" -eq 1 ] check",
                )
                self.assertEqual(
                    len(guarded),
                    1,
                    "main %post must contain exactly one guarded launcher --set",
                )
                section, call = guarded[0]
                self.assertEqual(
                    section,
                    ("post", None),
                    "launcher --set must live in the main package %post",
                )
                launcher = EXPECTED_CANDIDATES[name][0]
                self.assertRegex(
                    call,
                    r"update-alternatives\s+--set\s+opencode\s+"
                    + re.escape(launcher)
                    + r"(?:\s|$)",
                    "fresh install must default to the package launcher",
                )

    def test_registrations_in_main_post_only(self):
        for name in SPECS:
            with self.subTest(spec=name):
                main_post = normalize_continuations(self.body(name, "post"))
                selinux_post = normalize_continuations(
                    self.body(name, "post", "selinux")
                )
                installs = re.findall(
                    r"update-alternatives\s+--install\s+"
                    r"/usr/bin/opencode\s+opencode\s+(\S+)\s+\d+",
                    main_post,
                )
                self.assertCountEqual(
                    installs,
                    EXPECTED_CANDIDATES[name],
                    "main %post must register all three alternatives candidates",
                )
                self.assertNotIn(
                    "update-alternatives",
                    selinux_post,
                    "selinux %post must not register alternatives",
                )

    def test_removals_guarded_in_main_postun_only(self):
        for name in SPECS:
            with self.subTest(spec=name):
                main_postun = normalize_continuations(self.body(name, "postun"))
                selinux_postun = normalize_continuations(
                    self.body(name, "postun", "selinux")
                )
                self.assertRegex(
                    main_postun,
                    r'if\s+\[\s*"\$1"\s+-eq\s+0\s*\]',
                    "main %postun must guard removals with [ \"$1\" -eq 0 ]",
                )
                removals = re.findall(
                    r"update-alternatives\s+--remove\s+opencode\s+(\S+)",
                    main_postun,
                )
                self.assertCountEqual(
                    removals,
                    EXPECTED_CANDIDATES[name],
                    "main %postun must remove all three alternatives candidates",
                )
                self.assertNotIn(
                    "update-alternatives",
                    selinux_postun,
                    "selinux %postun must not manage alternatives",
                )
                self.assertIn("semodule -r", selinux_postun)
                self.assertIn("semanage permissive -d", selinux_postun)

    def test_selinux_post_retains_selinux_installation(self):
        for name in SPECS:
            with self.subTest(spec=name):
                selinux_post = self.body(name, "post", "selinux")
                self.assertIn("semodule -i", selinux_post)
                self.assertIn("semanage permissive -a", selinux_post)

    def test_main_scriptlet_depends_on_alternatives(self):
        for name in SPECS:
            with self.subTest(spec=name):
                preamble = self.specs[name]["preamble"]
                # Only the main package preamble, before the first subpackage.
                main_section = re.split(r"^%description\b", preamble, maxsplit=1, flags=re.M)[0]
                self.assertRegex(
                    main_section,
                    r"(?m)^Requires\(post\):\s*alternatives\b",
                    "main package needs Requires(post): alternatives",
                )
                self.assertRegex(
                    main_section,
                    r"(?m)^Requires\(postun\):\s*alternatives\b",
                    "main package needs Requires(postun): alternatives",
                )


if __name__ == "__main__":
    unittest.main()
