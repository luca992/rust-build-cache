"""Gives unchanged files back the time the cached build saw, since a checkout makes every file newer than it.
Cargo's checksum freshness (https://github.com/rust-lang/cargo/issues/14136) would make this unnecessary."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

SQLX_SCHEMA_DEPENDENT_MACRO = r"(^|[^a-z_])(query(_file)?(_as|_scalar)?(_unchecked)?|migrate)!\("


def git_output(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], capture_output=True, text=True, check=True).stdout


def objects_by_path(repository: str) -> dict[str, str]:
    """Maps every file and directory in the repository's HEAD to its git mode, type and object id."""
    listing = git_output("-C", repository, "ls-tree", "-r", "-t", "-z", "HEAD")
    entries = (line.split("\t", 1) for line in listing.split("\0") if line)
    return {path: git_object for git_object, path in entries}


def migrations(objects_by_repository: dict[str, dict[str, str]]) -> dict[tuple[str, str], str]:
    return {
        (repository, path): git_object
        for repository, objects in objects_by_repository.items()
        for path, git_object in objects.items()
        if path.endswith("migrations")
    }


def crate_directory_of(path: str, crate_directories: set[str]) -> str | None:
    """The directory of the innermost crate that holds the path."""
    return next(
        (str(directory) for directory in [Path(path), *Path(path).parents] if str(directory) in crate_directories),
        None,
    )


def crates_with_sqlx_schema_dependent_macros(crate_directories: set[str]) -> set[str]:
    """Cargo tracks neither the database schema that sqlx query macros compile against nor the migrations
    that the migrate macro embeds, so these crates rebuild whenever a migrations directory changes."""
    search = subprocess.run(
        ["git", "grep", "-l", "-E", SQLX_SCHEMA_DEPENDENT_MACRO, "--", "*.rs"], capture_output=True, text=True
    )
    if search.returncode not in (0, 1):
        search.check_returncode()
    files = search.stdout.splitlines()
    return {directory for file in files if (directory := crate_directory_of(file, crate_directories))}


def main(record_file: Path, clippy_manifest: str | None, sqlx: bool) -> None:
    now = time.time()
    submodules = git_output("submodule", "foreach", "--quiet", "--recursive", 'echo "$displaypath"').splitlines()
    current_objects = {repository: objects_by_path(repository) for repository in [".", *submodules]}
    record = json.loads(record_file.read_text()) if record_file.exists() else {}
    recorded_objects = {
        repository: {path: entry["object"] for path, entry in entries.items()} for repository, entries in record.items()
    }
    database_schema_changed = sqlx and bool(record) and migrations(current_objects) != migrations(recorded_objects)
    crate_directories = (
        {str(Path(path).parent) for path in current_objects["."] if Path(path).name == "Cargo.toml"}
        if database_schema_changed
        else set()
    )
    rebuilt_crates = crates_with_sqlx_schema_dependent_macros(crate_directories) if database_schema_changed else set()

    new_record: dict[str, dict[str, dict]] = {}
    restored = 0
    for repository, objects in current_objects.items():
        recorded_entries = record.get(repository, {})
        new_record[repository] = {}
        for path, git_object in objects.items():
            recorded = recorded_entries.get(path)
            rebuilt = (
                bool(rebuilt_crates) and repository == "." and crate_directory_of(path, crate_directories) in rebuilt_crates
            )
            unchanged = recorded and recorded["object"] == git_object
            kept_for_clippy = recorded and repository == "." and path == clippy_manifest
            if (unchanged or kept_for_clippy) and not rebuilt:
                os.utime(Path(repository, path), (recorded["time"], recorded["time"]), follow_symlinks=False)
                new_record[repository][path] = {"object": git_object, "time": recorded["time"]}
                restored += 1
            else:
                new_record[repository][path] = {"object": git_object, "time": now}
    record_file.parent.mkdir(parents=True, exist_ok=True)
    record_file.write_text(json.dumps(new_record))

    total = sum(len(objects) for objects in current_objects.values())
    print(f"Restored the cached build's times on {restored} of {total} files and directories.")
    if rebuilt_crates:
        print(f"A migrations directory changed, so the {len(rebuilt_crates)} crates with sqlx macros rebuild.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("record_file", type=Path)
    parser.add_argument(
        "--clippy-manifest",
        help="keep this manifest's cached time: Clippy records the workspace's "
        "root Cargo.toml as an input of every crate it checks "
        "(https://github.com/rust-lang/rust/blob/1.100.1/src/tools/clippy/src/driver.rs#L94-L101)",
    )
    parser.add_argument("--sqlx", action="store_true", help="rebuild crates with sqlx macros after a migrations change")
    arguments = parser.parse_args()
    record_file = arguments.record_file.resolve()
    os.chdir(git_output("rev-parse", "--show-toplevel").strip())
    clippy_manifest = os.path.relpath(os.path.realpath(arguments.clippy_manifest)) if arguments.clippy_manifest else None
    main(record_file, clippy_manifest, arguments.sqlx)
