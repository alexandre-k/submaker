#!/usr/bin/env python3
"""Bump the subs-rs version across all manifests/packaging files, commit, tag, and optionally push."""

from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def run(cmd: list[str], *, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        check=check,
        text=True,
        capture_output=capture,
    )


def read_current_version() -> str:
    cargo_toml = (ROOT / "Cargo.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', cargo_toml, re.MULTILINE)
    if not match:
        sys.exit("Could not find package version in Cargo.toml")
    return match.group(1)


def compute_next_version(current: str, target: str) -> str:
    cur_match = SEMVER_RE.match(current)
    if not cur_match:
        sys.exit(f"Current version '{current}' is not X.Y.Z semver")
    major, minor, patch = (int(x) for x in cur_match.groups())

    if target == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if target == "minor":
        return f"{major}.{minor + 1}.0"
    if target == "major":
        return f"{major + 1}.0.0"

    target_match = SEMVER_RE.match(target)
    if not target_match:
        sys.exit(f"Invalid version or bump kind '{target}'. Use patch, minor, major, or X.Y.Z.")
    return ".".join(target_match.groups())


def replace_once(path: Path, pattern: str, replacement: str, *, flags: int = 0) -> bool:
    text = path.read_text(encoding="utf-8")
    new_text, count = re.subn(pattern, replacement, text, count=1, flags=flags)
    if count != 1:
        sys.exit(f"Expected 1 match for {pattern!r} in {path.relative_to(ROOT)}, found {count}")
    if new_text == text:
        return False
    path.write_text(new_text, encoding="utf-8")
    return True


def update_metainfo(path: Path, new_version: str, today: str) -> bool:
    text = path.read_text(encoding="utf-8")
    if f'version="{new_version}"' in text:
        return False
    entry = f'    <release version="{new_version}" date="{today}"/>\n'
    new_text, count = re.subn(r"(<releases>\n)", rf"\1{entry}", text, count=1)
    if count != 1:
        sys.exit(f"Expected <releases> block in {path.relative_to(ROOT)}")
    path.write_text(new_text, encoding="utf-8")
    return True


def update_files(new_version: str, today: str) -> list[Path]:
    changed: list[Path] = []

    cargo_toml = ROOT / "Cargo.toml"
    if replace_once(cargo_toml, r'^(version\s*=\s*)"[^"]+"', rf'\1"{new_version}"', flags=re.MULTILINE):
        changed.append(cargo_toml)

    gui_cargo_toml = ROOT / "gui/Cargo.toml"
    if replace_once(gui_cargo_toml, r'^(version\s*=\s*)"[^"]+"', rf'\1"{new_version}"', flags=re.MULTILINE):
        changed.append(gui_cargo_toml)

    build_dmg = ROOT / "packaging/macos/build-dmg.sh"
    dmg_changed = False
    for key in ("CFBundleVersion", "CFBundleShortVersionString"):
        if replace_once(
            build_dmg,
            rf"(<key>{key}</key>\s*<string>)[^<]+(</string>)",
            rf"\g<1>{new_version}\g<2>",
        ):
            dmg_changed = True
    if dmg_changed:
        changed.append(build_dmg)

    metainfo = ROOT / "packaging/flatpak/io.github.alexandre_k.SubtitleGenerator.metainfo.xml"
    if update_metainfo(metainfo, new_version, today):
        changed.append(metainfo)

    index_html = ROOT / "gui/assets/index.html"
    if replace_once(
        index_html,
        r'(class="brand-version">)v[^<]+(</span>)',
        rf"\g<1>v{new_version}\g<2>",
    ):
        changed.append(index_html)

    app_js = ROOT / "gui/assets/app.js"
    if replace_once(
        app_js,
        r'(health\.version\s*\|\|\s*)"[^"]+"',
        rf'\1"{new_version}"',
    ):
        changed.append(app_js)

    return changed


def refresh_lockfiles() -> list[Path]:
    updated: list[Path] = []
    if not shutil.which("cargo"):
        return updated

    run(["cargo", "update", "-p", "subs-rs", "--offline"])
    run(["cargo", "update", "-p", "subs-rs-gui", "--manifest-path", "gui/Cargo.toml", "--offline"])

    for lock in (ROOT / "Cargo.lock", ROOT / "gui/Cargo.lock"):
        status = run(["git", "status", "--porcelain", str(lock.relative_to(ROOT))], capture=True)
        if status.stdout.strip():
            updated.append(lock)
    return updated


def ensure_clean_tree() -> None:
    status = run(["git", "status", "--porcelain"], capture=True)
    if status.stdout.strip():
        sys.exit("Working tree is not clean. Commit or stash changes first (or pass --allow-dirty).")


def ensure_tag_absent(tag: str) -> None:
    existing = run(["git", "tag", "-l", tag], capture=True).stdout.strip()
    if existing:
        sys.exit(f"Tag '{tag}' already exists.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "target",
        help="Bump kind (patch, minor, major) or explicit version (e.g. 0.1.1 or v0.1.1)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print what would change without modifying files")
    parser.add_argument("--no-commit", action="store_true", help="Update files only; do not create a git commit")
    parser.add_argument("--no-tag", action="store_true", help="Do not create a git tag")
    parser.add_argument("--push", action="store_true", help="Push the commit and tag to origin")
    parser.add_argument("--allow-dirty", action="store_true", help="Allow running with uncommitted changes")
    args = parser.parse_args()

    if args.push and (args.no_commit or args.no_tag):
        sys.exit("--push requires both commit and tag creation (cannot combine with --no-commit or --no-tag)")

    current = read_current_version()
    new_version = compute_next_version(current, args.target)
    tag = f"v{new_version}"
    today = dt.date.today().isoformat()

    if args.dry_run:
        print(f"Current version: {current}")
        print(f"Next version:    {new_version} (tag: {tag}, date: {today})")
        print("Files that would be updated:")
        for rel in (
            "Cargo.toml",
            "gui/Cargo.toml",
            "Cargo.lock",
            "gui/Cargo.lock",
            "packaging/macos/build-dmg.sh",
            "packaging/flatpak/io.github.alexandre_k.SubtitleGenerator.metainfo.xml",
            "gui/assets/index.html",
            "gui/assets/app.js",
        ):
            print(f"  - {rel}")
        return

    if not args.allow_dirty and not args.no_commit:
        ensure_clean_tree()
    if not args.no_tag:
        ensure_tag_absent(tag)

    changed = update_files(new_version, today)
    changed.extend(refresh_lockfiles())

    if not changed:
        print(f"Already at version {new_version}.")
    else:
        print(f"Bumped version {current} -> {new_version} in:")
        for path in changed:
            print(f"  - {path.relative_to(ROOT)}")

    if not args.no_commit:
        if changed:
            run(["git", "add", *[str(p.relative_to(ROOT)) for p in changed]])
            run(["git", "commit", "-m", f"Release {tag}"])
        if not args.no_tag:
            run(["git", "tag", "-a", tag, "-m", f"Release {tag}"])
            print(f"Created tag {tag}")

    if args.push:
        run(["git", "push", "origin", "HEAD"])
        run(["git", "push", "origin", tag])
        print(f"Pushed HEAD and {tag} to origin (GitHub Release workflow will run).")
    elif not args.no_commit and not args.no_tag:
        print(f"\nNext step to trigger the GitHub Release:\n  git push origin HEAD && git push origin {tag}")


if __name__ == "__main__":
    main()
