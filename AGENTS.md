# Repository Guidelines

## Project Structure

This repository publishes the final Fovik Kernel 6.12 state for `popsicle`.
`patches/` contains the single combined source patch. `sources.lock.json`
pins the upstream ACK source and build toolchains. `metadata/` contains the
recorded build metadata, final kernel configuration, stock configuration,
and configuration difference.

`tools/bootstrap.py` fetches and verifies pinned upstream trees.
`tools/build.sh` prepares, builds, and packages the kernel in Linux or WSL2.
`build.py` configures and builds the prepared source. `pack.py` validates an
uncompressed ARM64 `Image` and creates the AnyKernel3 ZIP. `anykernel/`
contains the installer and tuning module. `certs/` and `kmi-extra-symbols`
are build inputs. Regression tests live in `tests/`.

## Build and Verification

Prepare the pinned source and toolchains, then build and package:

```bash
./tools/bootstrap.py
./tools/build.sh
```

Run installer and package regressions from WSL:

```bash
python3 -B -m unittest discover -s tests -v
```

An offline package check does not establish boot behavior. Record the tested
device, system build, kernel Build ID, Image hash, and ZIP hash for any new
release.

## Style and Naming

Use four spaces in Python, standard-library modules, `pathlib.Path`, and
checked subprocess calls. Keep shell code compatible with Android
`/system/bin/sh`. Use LF newlines, preserve executable modes, and update the
packer entry lists when adding package files.

The project name is `Fovik Kernel`, the author is `Z-Fovik-RT`, and the
compiler identity is `Z-Fovik-RT@FovikKernel`. Release tags use the actual
ISO week and revision letter, such as `26w52a`.

## Repository Contents

Keep one final source patch and one final flashable release. Do not commit
kernel images, flashable ZIPs, downloaded upstream trees, toolchains,
machine paths, scratch build directories, or earlier iterations. Upload the
ZIP as a GitHub Release asset.

## Commits

Use a short imperative subject with a scope, such as
`release: publish Fovik Kernel 26w52a`. Describe the behavior changed and list
validation results. Include the final Image and ZIP SHA-256 values when a
package changes.

