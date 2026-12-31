#!/usr/bin/env python3
"""Release and changed-package policy for controlled COPR builds.

This module has no GitHub or COPR network access. It maps changed repository
paths to packages and decides whether a build is needed and which RPM
Version/Release pair to use.

CLIs:
    build_policy.py changed
        Read newline-separated paths on stdin; print selected package names.

    build_policy.py plan --upstream V --latest-nvr NVR \
        --package-changed true|false --force true|false
        Print `build=...`, `version=...`, `release=...` for $GITHUB_ENV.
"""

import argparse
import re
import sys
from collections.abc import Iterable

PACKAGE_PATH_MAP = {
    "opencode.spec": frozenset({"opencode"}),
    "opencode1.spec": frozenset({"opencode1"}),
    "greywall.spec": frozenset({"greywall"}),
    "greyproxy.spec": frozenset({"greyproxy"}),
    # Shared by opencode.spec and opencode1.spec.
    "sources/opencode.te": frozenset({"opencode", "opencode1"}),
    "sources/opencode.fc": frozenset({"opencode", "opencode1"}),
    "sources/opencode-launch": frozenset({"opencode", "opencode1"}),
    "sources/opencode-sandbox.sh": frozenset({"opencode", "opencode1"}),
    "sources/greyproxy.service": frozenset({"greyproxy"}),
}

NVR_RELEASE_RE = re.compile(r"^([0-9]+)(?:\.[^\s]+)?$")


def _normalize_path(path: str) -> str:
    path = path.strip()
    while path.startswith("./"):
        path = path[2:]
    return path


def changed_packages(paths: Iterable[str]) -> set[str]:
    """Return package names affected by the given repository paths."""
    packages = set()
    for path in paths:
        packages.update(PACKAGE_PATH_MAP.get(_normalize_path(path), ()))
    return packages


def _parse_latest_nvr(latest_nvr: str):
    """Split VERSION-RELEASE[.DIST] at its last hyphen."""
    version, separator, release = latest_nvr.rpartition("-")
    if not separator or not version or not release:
        raise ValueError(
            f"malformed latest NVR {latest_nvr!r}: expected VERSION-RELEASE[.DIST]"
        )
    match = NVR_RELEASE_RE.match(release)
    if not match:
        raise ValueError(
            f"malformed latest NVR {latest_nvr!r}: release must start with a number"
        )
    return version, int(match.group(1))


def _version_key(version: str):
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        raise ValueError(
            f"malformed version {version!r}: expected numeric dotted version"
        ) from None


def _compare_versions(left: str, right: str) -> int:
    left_key = list(_version_key(left))
    right_key = list(_version_key(right))
    width = max(len(left_key), len(right_key))
    left_key.extend([0] * (width - len(left_key)))
    right_key.extend([0] * (width - len(right_key)))
    if left_key > right_key:
        return 1
    if left_key < right_key:
        return -1
    return 0


def _skip_plan() -> dict:
    return {"build": False, "version": "", "release": 0}


def plan_build(
    upstream: str,
    latest_nvr: str,
    package_changed: bool,
    force: bool,
) -> dict:
    """Decide whether to build and which Version/Release to use."""
    upstream = (upstream or "").strip()
    if not upstream:
        return _skip_plan()

    latest_nvr = (latest_nvr or "").strip()
    if not latest_nvr:
        return {"build": True, "version": upstream, "release": 1}

    latest_version, latest_release = _parse_latest_nvr(latest_nvr)
    comparison = _compare_versions(upstream, latest_version)

    if comparison > 0:
        return {"build": True, "version": upstream, "release": 1}

    if comparison == 0:
        if force:
            return {"build": True, "version": upstream, "release": latest_release}
        if package_changed:
            return {
                "build": True,
                "version": upstream,
                "release": latest_release + 1,
            }
        return _skip_plan()

    # Upstream is behind COPR; only a manual force build overrides that.
    if force:
        return {"build": True, "version": upstream, "release": 1}
    return _skip_plan()


def _parse_bool(value: str) -> bool:
    if value == "true":
        return True
    if value == "false":
        return False
    raise argparse.ArgumentTypeError("expected 'true' or 'false'")


def _format_bool(value: bool) -> str:
    return "true" if value else "false"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "changed",
        help="read changed paths on stdin and print affected packages",
    )

    plan_parser = subparsers.add_parser(
        "plan",
        help="compute build decision and Version/Release for $GITHUB_ENV",
    )
    plan_parser.add_argument("--upstream", required=True)
    plan_parser.add_argument("--latest-nvr", required=True)
    plan_parser.add_argument(
        "--package-changed", required=True, type=_parse_bool
    )
    plan_parser.add_argument("--force", required=True, type=_parse_bool)

    args = parser.parse_args(argv)

    if args.command == "changed":
        for package in sorted(changed_packages(sys.stdin.read().splitlines())):
            print(package)
        return 0

    try:
        plan = plan_build(
            upstream=args.upstream,
            latest_nvr=args.latest_nvr,
            package_changed=args.package_changed,
            force=args.force,
        )
    except ValueError as exc:
        parser.error(str(exc))

    print(f"build={_format_bool(plan['build'])}")
    print(f"version={plan['version']}")
    print(f"release={plan['release']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
