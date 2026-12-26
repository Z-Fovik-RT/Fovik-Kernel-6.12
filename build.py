#!/usr/bin/env python3
"""Build Fovik Kernel from the pinned ACK source and Linux toolchains."""

import argparse
import ast
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile


def prepare_symbol_lists(source, workspace, output):
    additional_lists = None
    for statement in ast.parse((source / "BUILD.bazel").read_text()).body:
        if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
            continue
        call = statement.value
        if not isinstance(call.func, ast.Name) or call.func.id != "filegroup":
            continue
        keywords = {keyword.arg: keyword.value for keyword in call.keywords}
        if ast.literal_eval(keywords["name"]) == "aarch64_additional_kmi_symbol_lists":
            additional_lists = ast.literal_eval(keywords["srcs"])
            break
    if additional_lists is None:
        raise ValueError("Unable to find the source's ARM64 KMI symbol lists.")

    abi_tools = workspace / "build/kernel/abi"
    subprocess.run(
        [sys.executable, str(abi_tools / "process_symbols.py"),
         "--in-dir", str(source), "--out-dir", str(output),
         "--out-file", "abi_symbollist", "gki/aarch64/symbols/base", *additional_lists],
        check=True,
    )
    with (output / "abi_symbollist").open("rb") as merged:
        with (output / "abi_symbollist.raw").open("wb") as flattened:
            subprocess.run(
                [sys.executable, str(abi_tools / "flatten_symbol_list.py")],
                stdin=merged, stdout=flattened, check=True,
            )
    whitelist = output / "abi_symbollist.raw"
    symbols = set(whitelist.read_text().splitlines())
    extra_symbols = Path(__file__).resolve().parent / "kmi-extra-symbols"
    symbols.update(extra_symbols.read_text().splitlines())
    whitelist.write_text("\n".join(sorted(symbols)) + "\n")
    module_rules = runpy.run_path(str(source / "modules.bzl"))
    modules = module_rules["get_gki_protected_modules_list"]("arm64")
    (output / "protected_module_names_list").write_text(
        "".join(module.removesuffix(".ko") + "\n" for module in modules)
    )


def collect_source_patch(source):
    """Capture tracked and untracked source changes without touching the real index."""
    with tempfile.TemporaryDirectory(prefix="source-patch-") as temporary:
        index = Path(temporary) / "index"
        environment = os.environ.copy()
        environment["GIT_INDEX_FILE"] = str(index)
        changed_paths = subprocess.check_output(
            ["git", "-C", str(source), "diff", "--name-only", "-z", "HEAD"]
        ).split(b"\0")
        untracked_paths = subprocess.check_output(
            ["git", "-C", str(source), "ls-files", "--others", "--exclude-standard", "-z"]
        ).split(b"\0")
        pathspecs = sorted(set(changed_paths + untracked_paths) - {b""})
        subprocess.run(
            ["git", "-C", str(source), "read-tree", "HEAD"],
            env=environment, check=True,
        )
        if pathspecs:
            subprocess.run(
                ["git", "-C", str(source), "add", "--all",
                 "--pathspec-from-file=-", "--pathspec-file-nul"],
                input=b"\0".join(pathspecs) + b"\0", env=environment, check=True,
            )
        return subprocess.check_output(
            ["git", "-C", str(source), "diff", "--cached", "--binary", "HEAD"],
            env=environment,
        )


def build(arguments):
    source = arguments.source.resolve()
    workspace = arguments.workspace.resolve()
    output = arguments.out.resolve()
    rust = arguments.rust.resolve()
    stock_config = arguments.stock_config.resolve()
    initial_config = arguments.initial_config.resolve()
    trusted_cert = arguments.trusted_cert.resolve()
    clang = workspace / "prebuilts/clang/host/linux-x86/clang-r536225"
    kernel_tools = workspace / "prebuilts/kernel-build-tools/linux-x86"
    required = [source / "Makefile", source / "build.config.constants",
                stock_config, initial_config, trusted_cert,
                clang / "bin/clang", rust / "bin/rustc",
                rust / "lib/rustlib/src/rust/library/core/src/lib.rs"]
    for path in required:
        if not path.is_file():
            raise FileNotFoundError(f"Required build input is missing: {path}")
    constants = (source / "build.config.constants").read_text().splitlines()
    if "BRANCH=android16-6.12" not in constants or "KMI_GENERATION=6" not in constants:
        raise ValueError("Source must use Android 16 / 6.12 / KMI 6.")

    output.mkdir(parents=True, exist_ok=True)
    with (output / ".build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        environment = os.environ.copy()
        binary_dirs = [rust / "bin", clang / "bin",
                       workspace / "prebuilts/clang-tools/linux-x86/bin",
                       workspace / "prebuilts/build-tools/linux-x86/bin",
                       workspace / "prebuilts/build-tools/path/linux-x86",
                       kernel_tools / "bin"]
        environment["PATH"] = os.pathsep.join(map(str, binary_dirs)) + os.pathsep + environment["PATH"]
        environment["LIBCLANG_PATH"] = str(clang / "lib")
        environment["LD_LIBRARY_PATH"] = os.pathsep.join(
            [str(kernel_tools / "lib64"), str(clang / "lib"),
             environment.get("LD_LIBRARY_PATH", "")]
        ).rstrip(os.pathsep)
        environment["BISON_PKGDATADIR"] = str(workspace / "prebuilts/build-tools/common/bison")
        environment["M4"] = str(workspace / "prebuilts/build-tools/linux-x86/bin/m4")
        environment["RUST_LIB_SRC"] = str(rust / "lib/rustlib/src/rust/library")
        # tools/scripts/Makefile.include uses PWD unquoted after make -C.
        environment["PWD"] = str(source)
        environment["KBUILD_BUILD_USER"] = "Z-Fovik-RT"
        environment["KBUILD_BUILD_HOST"] = "FovikKernel"
        environment["KBUILD_BUILD_VERSION"] = "1"
        environment["KBUILD_GENDWARFKSYMS_STABLE"] = "1"
        environment["RUSTC_FORCE_RUSTC_VERSION"] = "rustc-android"
        environment["LOCALVERSION"] = ""
        environment["LC_ALL"] = "C"
        commit_time = subprocess.check_output(
            ["git", "-C", str(source), "show", "-s", "--format=%ct", "HEAD"], text=True
        ).strip()
        environment["KBUILD_BUILD_TIMESTAMP"] = datetime.fromtimestamp(
            int(commit_time), timezone.utc
        ).strftime("%Y-%m-%d %H:%M:%S")
        environment["TZ"] = "UTC"
        environment["SOURCE_DATE_EPOCH"] = commit_time
        commit = subprocess.check_output(
            ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
        ).strip()
        release_tag = ""
        release = "6.12.69-android16-6-4k-Z-Fovik-RT"
        make = ["make", "-C", str(source), f"O={output}", "ARCH=arm64",
                "EXTRAVERSION=-android16-6", "LLVM=1", "LLVM_IAS=1",
                "KCFLAGS=-D__ANDROID_COMMON_KERNEL__",
                f"HOSTCFLAGS=-I{kernel_tools / 'include'}",
                f"HOSTLDFLAGS=-L{kernel_tools / 'lib64'} -Wl,-rpath,{kernel_tools / 'lib64'}"]
        version = subprocess.check_output(
            [*make, "--no-print-directory", "-s", "kernelversion"], env=environment, text=True
        ).strip()
        if version != "6.12.69-android16-6":
            raise ValueError(
                f"Expected source version 6.12.69-android16-6, found {version}."
            )
        if not (output / ".config").exists():
            shutil.copyfile(initial_config, output / ".config")
        shutil.copyfile(trusted_cert, output / "stock-gki.pem")
        subprocess.run(
            [str(source / "scripts/config"), "--file", str(output / ".config"),
             "--set-str", "SYSTEM_TRUSTED_KEYS", "stock-gki.pem",
             "--set-str", "LOCALVERSION", "-4k-Z-Fovik-RT",
             "--disable", "LOCALVERSION_AUTO"],
            check=True,
        )
        prepare_symbol_lists(source, workspace, output)
        subprocess.run([*make, "olddefconfig"], env=environment, check=True)
        subprocess.run([*make, "syncconfig"], env=environment, check=True)
        subprocess.run([*make, "prepare"], env=environment, check=True)
        configured_release = subprocess.check_output(
            [*make, "--no-print-directory", "-s", "kernelrelease"],
            env=environment, text=True,
        ).strip()
        if configured_release != release:
            raise ValueError(
                f"Configured kernel release differs: expected {release}, found {configured_release}."
            )
        generated_release = output / "include/config/kernel.release"
        if not generated_release.is_file() or generated_release.read_text().strip() != release:
            raise ValueError("Generated include/config/kernel.release differs from the configured release.")
        generated_config = output / "include/config/auto.conf"
        if not generated_config.is_file():
            raise ValueError("Generated include/config/auto.conf is missing.")
        if "CONFIG_LOCALVERSION=-4k-Z-Fovik-RT" not in generated_config.read_text():
            raise ValueError("Generated include/config/auto.conf has an unexpected local version.")
        with (output / "stock-config.diff").open("w") as difference:
            subprocess.run([sys.executable, str(source / "scripts/diffconfig"),
                            str(stock_config), str(output / ".config")],
                           stdout=difference, check=True)
        from pack import inspect_image

        config = (output / ".config").read_text().splitlines()
        for entry in ["CONFIG_ARM64_4K_PAGES=y", "CONFIG_MODVERSIONS=y",
                      "CONFIG_RUST=y", "CONFIG_LTO_NONE=y",
                      "CONFIG_TRIM_UNUSED_KSYMS=y", "CONFIG_MODULE_SIG_PROTECT=y"]:
            if entry not in config:
                raise ValueError(f"Required configuration differs: {entry}")
        print(f"Configured {release}; differences saved in {output / 'stock-config.diff'}", flush=True)
        if arguments.config_only:
            return
        build_targets = ["Image"]
        if arguments.modules:
            build_targets.append("modules")
        build_command = [*make, f"-j{arguments.jobs}", *build_targets]
        with (output / "build.log").open("w") as log:
            subprocess.run(build_command, env=environment, stdout=log,
                           stderr=subprocess.STDOUT, check=True)
        image = output / "arch/arm64/boot/Image"
        image_data = image.read_bytes()
        actual_release = inspect_image(image_data)
        if actual_release != release:
            raise ValueError(f"Image release differs: {actual_release}")
        metadata = {
            "source_commit": commit,
            "source_status": subprocess.check_output(
                ["git", "-C", str(source), "status", "--short"], text=True),
            "release": release,
            "project": "Fovik Kernel",
            "author": "Z-Fovik-RT",
            "version_tag": release_tag,
            "image_sha256": hashlib.sha256(image_data).hexdigest(),
            "stock_config_sha256": hashlib.sha256(stock_config.read_bytes()).hexdigest(),
            "config_sha256": hashlib.sha256((output / ".config").read_bytes()).hexdigest(),
            "trusted_cert_sha256": hashlib.sha256(trusted_cert.read_bytes()).hexdigest(),
            "extra_kmi_symbols_sha256": hashlib.sha256(
                (Path(__file__).resolve().parent / "kmi-extra-symbols").read_bytes()
            ).hexdigest(),
            "merged_kmi_symbols_sha256": hashlib.sha256(
                (output / "abi_symbollist.raw").read_bytes()
            ).hexdigest(),
            "clang": subprocess.check_output([str(clang / "bin/clang"), "--version"],
                                             env=environment, text=True).strip(),
            "rust": subprocess.check_output([str(rust / "bin/rustc"), "--version"],
                                            env=environment, text=True).strip(),
            "make_command": build_command,
            "build_environment": {key: environment[key] for key in [
                "KBUILD_GENDWARFKSYMS_STABLE", "KBUILD_BUILD_TIMESTAMP",
                "KBUILD_BUILD_USER", "KBUILD_BUILD_HOST", "KBUILD_BUILD_VERSION",
                "RUSTC_FORCE_RUSTC_VERSION", "LOCALVERSION", "SOURCE_DATE_EPOCH", "TZ", "LC_ALL",
                "M4", "BISON_PKGDATADIR",
                "LIBCLANG_PATH", "RUST_LIB_SRC",
            ]},
        }
        source_diff = collect_source_patch(source)
        (output / "source.patch").write_bytes(source_diff)
        metadata["source_patch_sha256"] = hashlib.sha256(source_diff).hexdigest()
        (output / "build.json").write_text(json.dumps(metadata, indent=2) + "\n")
        print(f"Built {image}\nImage SHA-256 {metadata['image_sha256']}", flush=True)


def main():
    repository = Path(__file__).resolve().parent
    root = repository / ".fovik-build"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=root / "source")
    parser.add_argument("--workspace", type=Path, default=root / "workspace")
    parser.add_argument("--rust", type=Path, default=root / "rust")
    parser.add_argument("--stock-config", type=Path,
                        default=repository / "metadata/stock-boot.config")
    parser.add_argument("--initial-config", type=Path,
                        default=repository / "metadata/final.config")
    parser.add_argument("--trusted-cert", type=Path,
                        default=repository / "certs/stock-gki.pem")
    parser.add_argument("--out", type=Path, default=root / "out")
    parser.add_argument("--jobs", type=int, default=min(os.cpu_count() or 1, 12))
    parser.add_argument("--config-only", action="store_true")
    parser.add_argument("--modules", action="store_true",
                        help="also build configured kernel modules for compatibility checks")
    arguments = parser.parse_args()
    if arguments.jobs < 1:
        parser.error("--jobs must be positive")
    try:
        build(arguments)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
