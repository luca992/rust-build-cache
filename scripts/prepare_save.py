"""Counts the units the recorded cargo builds compiled, then deletes the builds and downloads they did not use,
since cargo keeps every earlier `<package>/<hash>` build and downloaded version."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path


def cargo_messages(path: Path) -> Iterator[dict]:
    for line in path.read_text().splitlines():
        if line.startswith("{"):
            yield json.loads(line)


def produced_paths(message: dict) -> list[Path]:
    if message.get("reason") == "compiler-artifact":
        return [Path(file) for file in message["filenames"]]
    if message.get("reason") == "build-script-executed":
        return [Path(message["out_dir"])]
    return []


def package_name(package_id: str) -> str:
    """The name in a package ID such as `registry+https://...#itoa@1.0.10` or `path+file:///.../app#0.1.0`."""
    location, _, fragment = package_id.rpartition("#")
    return fragment.rpartition("@")[0] if "@" in fragment else location.rstrip("/").rpartition("/")[2]


def copied_artifact_build(path: Path, message: dict, target_dir: Path) -> Path | None:
    """The build of an artifact that cargo reports only where it copies it, such as a binary in
    `target/debug/`: the newest build of its package whose fingerprint is named after the target."""
    package = package_name(message["package_id"])
    fingerprint = f"{message['target']['kind'][0]}-{message['target']['name']}"
    for directory in path.parents:
        if not directory.is_relative_to(target_dir):
            break
        package_directory = directory / "build" / package
        if package_directory.is_dir():
            fingerprints = [build / "fingerprint" / fingerprint for build in package_directory.iterdir()]
            existing = [file for file in fingerprints if file.exists()]
            return max(existing, key=lambda file: file.stat().st_mtime).parent.parent if existing else None
    return None


def used_builds(messages: list[dict], target_dir: Path) -> dict[Path, set[str]] | None:
    """Maps each build directory the messages used to the `<package>/<hash>` builds they used in it, or None
    when cargo uses the older layout that keeps libraries in `deps/`."""
    builds: dict[Path, set[str]] = {}
    for message in messages:
        for path in (path.resolve() for path in produced_paths(message)):
            if not path.is_relative_to(target_dir):
                continue
            parts = path.relative_to(target_dir).parts
            build_index = parts.index("build") if "build" in parts else len(parts)
            if "deps" in parts[:build_index]:
                return None
            if len(parts) <= build_index + 2:
                build = copied_artifact_build(path, message, target_dir)
                if build is None:
                    continue
                parts = build.relative_to(target_dir).parts
                build_index = len(parts) - 3
            package, build_hash = parts[build_index + 1 : build_index + 3]
            builds.setdefault(target_dir.joinpath(*parts[: build_index + 1]), set()).add(f"{package}/{build_hash}")
    return builds


def prune_builds(builds_by_directory: dict[Path, set[str]]) -> None:
    kept = deleted = 0
    for build_directory, used in builds_by_directory.items():
        for package in (entry for entry in build_directory.iterdir() if entry.is_dir()):
            for build in (entry for entry in package.iterdir() if entry.is_dir()):
                if f"{package.name}/{build.name}" in used:
                    kept += 1
                else:
                    shutil.rmtree(build)
                    deleted += 1
    print(f"Kept {kept} builds this build used and deleted {deleted} earlier ones.")


def prune_downloads(lock_file: Path) -> None:
    packages = (dict(re.findall(r'^(\w+) = "([^"]*)"$', block, re.M)) for block in lock_file.read_text().split("[[package]]"))
    locked = {
        f"{package['name']}-{package['version']}.crate"
        for package in packages
        if package.get("source", "").startswith(("registry+", "sparse+"))
    }
    downloads = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"), "registry", "cache")
    unused = [crate for crate in downloads.glob("*/*.crate") if crate.name not in locked]
    for crate in unused:
        crate.unlink()
    print(f"Deleted {len(unused)} downloaded crates the lock file does not list.")


def main() -> None:
    messages_file = Path(os.environ["RUST_BUILD_CACHE_MESSAGES"])
    if not messages_file.exists():
        print(f"::warning::No cargo messages at {messages_file}, so the cache is not saved. Run cargo with "
              '`--message-format json-render-diagnostics >> "$RUST_BUILD_CACHE_MESSAGES"`.')
        rebuilt = 0
    else:
        messages = list(cargo_messages(messages_file))
        rebuilt = sum(1 for message in messages if message.get("reason") == "compiler-artifact" and not message["fresh"])
        if rebuilt == 0:
            print("The build compiled nothing, so the restored cache is still current.")
        else:
            builds = used_builds(messages, Path(os.environ["RUST_BUILD_CACHE_TARGET_DIR"]).resolve())
            if builds is None:
                print("::notice::This cargo keeps libraries in deps/, so earlier builds are not pruned.")
            else:
                prune_builds(builds)
            lock_file = Path(os.environ["RUST_BUILD_CACHE_WORKSPACE"], "Cargo.lock")
            if lock_file.exists():
                prune_downloads(lock_file)
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"rebuilt={rebuilt}\n")


if __name__ == "__main__":
    main()
