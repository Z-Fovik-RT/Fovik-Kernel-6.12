#!/usr/bin/env python3
"""Validate an ARM64 GKI Image and create the popsicle AnyKernel3 ZIP."""

import argparse
import json
import hashlib
import os
from pathlib import Path
import re
import ssl
import stat
import struct
import tempfile
import zipfile
import zlib


PACKAGE_DIR = Path(__file__).resolve().parent / "anykernel"
DIST_DIR = Path(__file__).resolve().parent / "dist"
PACKAGE_PREFIX = "6.12.69-android16-6-4k"
PACKAGE_NAME = "Fovik-Kernel-popsicle"
PACKAGE_FILES = (
    "LICENSE",
    "anykernel.sh",
    "META-INF/com/google/android/update-binary",
    "META-INF/com/google/android/updater-script",
    "tools/ak3-core.sh",
    "tools/busybox",
    "tools/magiskboot",
    "fovik-boot.sh",
    "fovik-performance.sh",
    "post-fs-data.sh",
    "service.sh",
    "module.prop",
    "system.prop",
)
EXECUTABLE_FILES = {
    "anykernel.sh",
    "META-INF/com/google/android/update-binary",
    "tools/ak3-core.sh",
    "tools/busybox",
    "tools/magiskboot",
    "fovik-boot.sh",
    "fovik-performance.sh",
    "post-fs-data.sh",
    "service.sh",
}
TARGET_RELEASE = re.compile(rb"6\.12\.69-android16-6-4k-Z-Fovik-RT")


def default_output_path(release):
    return DIST_DIR / f"{PACKAGE_PREFIX}-{PACKAGE_NAME}.zip"

PERFORMANCE_PROPERTIES = {
    "ro.audio.ullunique": "true",
    "dalvik.vm.isa.arm64.features": "runtime",
    "dalvik.vm.isa.arm64.variant": "oryon",
    "ro.bionic.cpu_variant": "oryon",
    "ro.odm.mm.vibrator.lowPowerMode": "false",
    "persist.sys.xring_extm.enable": "true",
    "persist.sys.umms.v2": "true",
    "persist.sys.umms": "false",
    "persist.sys.umms.launch_time_scale": "200",
    "persist.sys.umms.pressure_window_ms": "500",
    "persist.sys.umms.scheduled_window_ms": "500",
    "persist.sys.umms.selfcheck_interval_ms": "200",
    "sys.haptic.lowPowerMode": "false",
    "sys.haptic.BCLMode": "false",
}


def inspect_performance_sh(data):
    if not data.startswith(b"#!/system/bin/sh\n"):
        raise ValueError("Fovik boot-tuning script has an unexpected interpreter.")


def inspect_dynamic_installer(data):
    required_fragments = (
        b"/data/adb/modules/fovik-kernel-tune",
        b"fovik-performance.sh",
        b"post-fs-data.sh",
        b"service.sh",
        b"system.prop",
        b"fovik_stage_tuning_module",
        b"fovik_activate_tuning_module",
        b"fovik_finish_install",
    )
    for fragment in required_fragments:
        if fragment not in data:
            raise ValueError(f"Fovik installer is missing: {fragment.decode()}.")


def kernel_build_id(image_data):
    # The two embedded vDSOs also carry GNU build IDs. Only the main kernel
    # has init/version.c's Linux LTO note immediately before the GNU note.
    lto_note = struct.pack("<III8sI", 6, 4, 0x101, b"Linux", 0)
    gnu_header = struct.pack("<III4s", 4, 20, 3, b"GNU")
    marker = lto_note + gnu_header
    offset = image_data.find(marker)
    if offset < 0 or image_data.find(marker, offset + 1) >= 0:
        raise ValueError("Cannot identify a unique kernel GNU build ID.")
    start = offset + len(marker)
    build_id = image_data[start:start + 20]
    if len(build_id) != 20 or not any(build_id):
        raise ValueError("Invalid kernel GNU build ID.")
    return build_id.hex()


def read_package_files(image_data=None):
    files = {name: (PACKAGE_DIR / name).read_bytes() for name in PACKAGE_FILES}
    for name, data in files.items():
        if name.endswith((".sh", ".prop")):
            if b"\r" in data or data.startswith(b"\xef\xbb\xbf") or not data.endswith(b"\n"):
                raise ValueError(f"{name} must use LF newlines, end with a newline, and omit a BOM.")
    lines = files["system.prop"].decode("ascii").splitlines()
    properties = dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))
    if properties != PERFORMANCE_PROPERTIES or len(properties) != len(lines):
        raise ValueError("Fovik system.prop differs from the requested defaults or has duplicate keys.")
    if not files["module.prop"].startswith(b"id=fovik-kernel-tune\n"):
        raise ValueError("Fovik KernelSU module metadata is invalid.")
    if image_data is not None:
        if b"kernelBuildId=" in files["module.prop"]:
            raise ValueError("kernelBuildId is generated from Image during packaging.")
        files["module.prop"] += f"kernelBuildId={kernel_build_id(image_data)}\n".encode("ascii")
    for name in ("post-fs-data.sh", "service.sh"):
        if not files[name].startswith(b"#!/system/bin/sh\n"):
            raise ValueError(f"{name} has an unexpected interpreter.")
    if b'"$MODDIR/fovik-performance.sh" early' not in files["post-fs-data.sh"]:
        raise ValueError("The early boot script must call the Fovik tuning entry point.")
    if b'"$MODDIR/fovik-performance.sh" boot' not in files["service.sh"]:
        raise ValueError("The service script must call the Fovik tuning entry point.")
    inspect_performance_sh(files["fovik-performance.sh"])
    inspect_dynamic_installer(files["anykernel.sh"])
    return files


def inspect_image(data):
    if len(data) < 64 or data[56:60] != b"ARM\x64":
        raise ValueError("Expected an uncompressed ARM64 Image with a valid header.")
    flags = struct.unpack_from("<Q", data, 24)[0]
    if (flags >> 1) & 3 != 1:
        raise ValueError("Image header must specify 4 KiB pages.")
    image_size = struct.unpack_from("<Q", data, 16)[0]
    if not image_size:
        raise ValueError("ARM64 Image does not declare an effective memory size.")

    releases = set(re.findall(rb"Linux version ([^ \x00\n]+)", data))
    if len(releases) != 1:
        raise ValueError("Expected exactly one kernel release in the Image.")
    release = releases.pop()
    if not TARGET_RELEASE.fullmatch(release):
        raise ValueError("Image must target 6.12.69-android16-6.")

    start = data.find(b"IKCFG_ST")
    if start < 0:
        raise ValueError("Embedded IKCONFIG is required for configuration checks.")
    config_text = zlib.decompress(data[start + 8:], 31).decode("utf-8")
    config = {}
    for line in config_text.splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            config[key] = value

    for key in ("CONFIG_ARM64_4K_PAGES", "CONFIG_MODVERSIONS", "CONFIG_RUST",
                "CONFIG_LTO_NONE", "CONFIG_TRIM_UNUSED_KSYMS", "CONFIG_MODULE_SIG_PROTECT"):
        if config.get(key) != "y":
            raise ValueError(f"Required configuration differs: {key}=y.")
    certificate_file = Path(__file__).resolve().parent / "certs/stock-gki.pem"
    certificate = ssl.PEM_cert_to_DER_cert(certificate_file.read_text())
    if certificate not in data:
        raise ValueError("Image must contain the stock GKI module-verification certificate.")
    return release.decode("ascii")


def make_zip(image_data, release, output, build_info_path):
    files = read_package_files(image_data)
    files["Image"] = image_data
    image_hash = hashlib.sha256(image_data).hexdigest()
    version = f"{release}\nImage SHA-256 {image_hash}\n"
    for name in ("module.prop", "system.prop", "post-fs-data.sh", "service.sh", "fovik-performance.sh"):
        version += f"{name} SHA-256 {hashlib.sha256(files[name]).hexdigest()}\n"
    if build_info_path is not None:
        build_info = json.loads(build_info_path.read_text(encoding="utf-8"))
        if build_info.get("release") != release or build_info.get("image_sha256") != image_hash:
            raise ValueError("Build metadata does not match the kernel Image.")
        files["build-info.json"] = json.dumps(
            build_info, indent=2, sort_keys=True
        ).encode("utf-8") + b"\n"
        version += f"Project {build_info.get('project', 'Fovik Kernel')}\n"
        version += f"Author {build_info.get('author', 'Z-Fovik-RT')}\n"
        if build_info.get("version_tag"):
            version += f"Version {build_info['version_tag']}\n"
        version += f"Source commit {build_info['source_commit']}\n"
        version += f"Rust {build_info['rust']}\n"
        version += f"Clang {build_info['clang']}\n"
        version += f"Source patch SHA-256 {build_info['source_patch_sha256']}\n"
    files["version"] = version.encode("ascii")

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    with tempfile.TemporaryDirectory(prefix=".pack-", dir=output.parent) as temporary:
        temporary_zip = Path(temporary) / output.name
        with zipfile.ZipFile(temporary_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(files.items()):
                entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                entry.create_system = 3
                mode = 0o755 if name in EXECUTABLE_FILES else 0o644
                entry.external_attr = (stat.S_IFREG | mode) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, data, compresslevel=9)
        with zipfile.ZipFile(temporary_zip) as archive:
            if archive.testzip() is not None or set(archive.namelist()) != set(files):
                raise ValueError("ZIP readback verification failed.")
            for name, data in files.items():
                entry = archive.getinfo(name)
                expected_mode = 0o755 if name in EXECUTABLE_FILES else 0o644
                actual_mode = stat.S_IMODE(entry.external_attr >> 16)
                if actual_mode != expected_mode:
                    raise ValueError(f"Packaged {name} has an unexpected permission mode.")
                if archive.read(name) != data:
                    raise ValueError(f"Packaged {name} differs from the input.")
        # A hard link publishes the complete ZIP while refusing to replace an existing file.
        os.link(temporary_zip, output)
    return image_hash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="Path to the self-built, uncompressed Image")
    parser.add_argument(
        "--output", type=Path,
        help="Destination ZIP path (defaults to the standard Fovik filename in dist/)"
    )
    parser.add_argument("--build-info", type=Path, help="Metadata JSON produced by build.py")
    parser.add_argument("--check-only", action="store_true", help="Validate the Image and installer without writing a ZIP")
    arguments = parser.parse_args()
    try:
        image_data = arguments.image.read_bytes()
        release = inspect_image(image_data)
        print(f"Validated {release}, ARM64, 4 KiB pages")
        if arguments.check_only:
            read_package_files(image_data)
            print("Validated installer, tuning entry points, properties, and LF text files")
            return
        output = arguments.output or default_output_path(release)
        image_hash = make_zip(
            image_data, release, output.resolve(), arguments.build_info
        )
        print(f"ZIP {output.resolve()}")
        print(f"Image SHA-256 {image_hash}")
    except (OSError, ValueError, zlib.error, UnicodeError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
