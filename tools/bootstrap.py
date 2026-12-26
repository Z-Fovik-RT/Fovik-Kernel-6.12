#!/usr/bin/env python3
"""Fetch the pinned Fovik Kernel source tree and build toolchains."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


REPOSITORY = Path(__file__).resolve().parents[1]
LOCK_PATH = REPOSITORY / "sources.lock.json"
PATCH_PATH = REPOSITORY / "patches/0001-fovik-6.12.69-popsicle-final.patch"


def git(path, *arguments, check=True):
    return subprocess.run(
        ["git", "-C", str(path), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=check,
    )


def ensure_checkout(path, entry, check_only):
    expected = entry["commit"]
    label = entry["name"]
    if path.exists():
        if (path / ".git").exists():
            actual = git(path, "rev-parse", "HEAD").stdout.strip()
            if actual != expected:
                raise RuntimeError(
                    f"{label} is at {actual}, expected {expected}: {path}"
                )
            print(f"verified {label}: {expected}")
            return
        if any(path.iterdir()):
            raise RuntimeError(f"{path} exists without Git metadata")
    if check_only:
        raise FileNotFoundError(f"{label} is missing: {path}")

    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    git(path, "remote", "add", "origin", entry["url"])
    attempts = [expected]
    if entry.get("fetch_ref"):
        attempts.append(entry["fetch_ref"])
    last_result = None
    for revision in attempts:
        last_result = git(
            path,
            "fetch",
            "--depth=1",
            "origin",
            revision,
            check=False,
        )
        if last_result.returncode == 0:
            break
    else:
        raise RuntimeError(
            f"Unable to fetch {label} from {entry['url']}: "
            f"{last_result.stderr.strip()}"
        )
    git(path, "checkout", "--detach", "-q", "FETCH_HEAD")
    actual = git(path, "rev-parse", "HEAD").stdout.strip()
    if actual != expected:
        raise RuntimeError(
            f"Fetched {label} at {actual}, expected {expected}"
        )
    print(f"fetched {label}: {expected}")


def patch_marker(source_commit, patch_hash):
    return {
        "source_commit": source_commit,
        "patch_sha256": patch_hash,
    }


def prepare_source(source, root, check_only):
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    source_entry = dict(lock["source"])
    source_entry["name"] = "Android Common Kernel source"
    ensure_checkout(source, source_entry, check_only)

    patch_hash = hashlib.sha256(PATCH_PATH.read_bytes()).hexdigest()
    marker_path = root / ".source-ready.json"
    marker = patch_marker(source_entry["commit"], patch_hash)
    marker_matches = False
    if marker_path.is_file():
        try:
            marker_matches = json.loads(marker_path.read_text()) == marker
        except json.JSONDecodeError:
            marker_matches = False

    forward = git(source, "apply", "--check", str(PATCH_PATH), check=False)
    reverse = git(source, "apply", "--reverse", "--check", str(PATCH_PATH), check=False)
    if forward.returncode == 0:
        if check_only:
            raise RuntimeError("The Fovik source patch has not been applied")
        git(source, "apply", str(PATCH_PATH))
        print("applied the final Fovik source patch")
    elif reverse.returncode == 0:
        print("verified the final Fovik source patch")
    elif marker_matches:
        print("verified a source tree with subsequent maintainer changes")
    else:
        raise RuntimeError(
            "The source tree matches neither the ACK base nor the final Fovik patch"
        )

    if not check_only and not marker_matches:
        marker_path.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")


def require_files(paths):
    missing = [str(path) for path in paths if not path.exists()]
    if missing:
        raise FileNotFoundError("Missing build inputs:\n" + "\n".join(missing))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPOSITORY / ".fovik-build")
    parser.add_argument("--source-dir", type=Path)
    parser.add_argument("--workspace-dir", type=Path)
    parser.add_argument("--rust-dir", type=Path)
    parser.add_argument("--check-only", action="store_true")
    arguments = parser.parse_args()

    root = arguments.root.resolve()
    source = (arguments.source_dir or root / "source").resolve()
    workspace = (arguments.workspace_dir or root / "workspace").resolve()
    rust = (arguments.rust_dir or root / "rust").resolve()
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))

    prepare_source(source, root, arguments.check_only)
    for entry in lock["toolchains"]:
        ensure_checkout(
            workspace / entry["path"],
            entry,
            arguments.check_only,
        )
    if arguments.rust_dir is None:
        ensure_checkout(rust, lock["rust"], arguments.check_only)
    else:
        print(f"using maintainer-supplied Rust toolchain: {rust}")

    require_files(
        [
            source / "Makefile",
            workspace / "build/kernel/abi/process_symbols.py",
            workspace / "build/kernel/abi/flatten_symbol_list.py",
            workspace / "prebuilts/clang/host/linux-x86/clang-r536225/bin/clang",
            workspace / "prebuilts/build-tools/linux-x86/bin/m4",
            workspace / "prebuilts/build-tools/common/bison",
            workspace / "prebuilts/clang-tools/linux-x86/bin",
            workspace / "prebuilts/kernel-build-tools/linux-x86/bin",
            workspace / "prebuilts/kernel-build-tools/linux-x86/lib64",
            rust / "bin/rustc",
            rust / "lib/rustlib/src/rust/library/core/src/lib.rs",
        ]
    )
    print(f"source: {source}")
    print(f"workspace: {workspace}")
    print(f"rust: {rust}")
    print("Fovik Kernel build inputs are ready")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Bootstrap failed: {error}")
