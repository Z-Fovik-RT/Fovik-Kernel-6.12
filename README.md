# Fovik Kernel 6.12

Fovik Kernel is a self-built Android Common Kernel package for Xiaomi 17 Pro
Max (`popsicle`, SM8850). This repository records the final self-built state
used for release `26w52a`.

## Final release

The GitHub release contains one flashable AnyKernel3 ZIP:

`6.12.69-android16-6-4k-Fovik-Kernel-popsicle-touch-mm-v2a.zip`

- Device: Xiaomi 17 Pro Max `popsicle`
- Android baseline: `OS4.0.10.0.XPBCNXM`, Android 17
- Kernel family: `6.12.69-android16-6`
- Page size: 4 KiB
- Kernel release: `6.12.69-android16-6-4k-Z-Fovik-RT`
- Build user and host: `Z-Fovik-RT@FovikKernel`
- Public ACK base: `android16-6.12-2026-03_r1`
- Base commit: `0f07e203bb2a92b13b96d410e74079537b9f5422`
- GNU Build ID: `90f018af5dca9aa7651a5e9fff16997d604106f8`
- Image SHA-256: `c68870d0ff154714974a4924a2368e5a88b9c52e8c478fb6409c602c2a214ea9`
- ZIP SHA-256: `56aca601fc9421a8973230b0f9809b8f4ad84003c05eb4aba53f1e77267b2c9e`

The package targets the recorded `popsicle` system and uses a hardened
AnyKernel3 installer. Back up the active boot partition before flashing.

## Included changes

- XRING O1 LZ4P compression support is registered as COMPRESS and SCOMP.
  The installed system can still select `lzo-rle` for `zram0`.
- O3-inspired touch QoS requests the next valid CPU frequency step and
  bounded DDR and LLCC bandwidth votes during consecutive touch input.
- O3-inspired empty page-table reclaim runs after eligible single-VMA
  `MADV_DONTNEED` operations and is enabled by `CONFIG_PT_RECLAIM`.
- A Linux 6.12 interconnect use-after-free fix is included.
- The boot tuning module applies haptic, audio, Oryon, XRING, and UMMS
  properties at early boot and after boot completion.
- The module conditionally enables vendor `xswapd` after matching the
  running kernel Build ID and current vendor controls.
- The installer validates the active slot, partition size, repacked image,
  and backup before one full boot write with readback verification.

The combined source delta is
`patches/0001-fovik-6.12.69-popsicle-final.patch`.

## Verification

The final image booted on Android 17 with `OS4.0.10.0.XPBCNXM`. The running
Build ID, boot kernel image, embedded configuration, and module files matched
the package.

- All 14 configured properties passed readback after both boot phases.
- Both touch devices bound to `fovik-touch`. Recorded touch windows issued
  paired DDR, LLCC, CPU frequency, and idle-delay requests.
- The page-table test reduced `VmPTE` after aligned `MADV_DONTNEED` ranges.
  Boundary, size, shared-mapping, and repeated-discard checks passed.
- The boot module recorded `xswapd` as `applied`.
- `lz4p-arm64` and `lz4p-scomp` were registered.

The observations verify that the mechanisms register and execute. Sustained
frame-time, thermal, power, memory-reclaim, and swap-performance benefits
were not established by the final on-device sample. During that sample,
`zram0` remained on `lzo-rle`, and the observed `xswapd` thread had no
recorded wake-up, reclaim, or writeback work.

## Repository layout

- `patches/`: final combined source delta against the public ACK commit.
- `sources.lock.json`: pinned source and toolchain repositories and commits.
- `metadata/`: final build metadata, final `.config`, stock configuration,
  and configuration diff.
- `tools/bootstrap.py`: fetches and verifies the pinned source and toolchains.
- `tools/build.sh`: prepares inputs, builds the kernel, and creates the ZIP.
- `build.py`: WSL kernel build entry point.
- `pack.py` and `anykernel/`: image validation and AnyKernel3 packaging.
- `tests/`: installer, tuning module, and package contract regressions.
- `certs/` and `kmi-extra-symbols`: GKI signing and symbol inputs.

## Building from source

Every Fovik source change is stored in this repository. The upstream ACK
source and required prebuilt tools are pinned by repository and commit in
`sources.lock.json`. The bootstrap script fetches those exact trees, verifies
their commits, applies the Fovik patch, and preserves later maintainer edits
on repeated runs.

Build in Linux or WSL2 with Git and Python 3:

```bash
./tools/build.sh
```

The first run downloads the ACK source, build helpers, Clang r536225, and
the pinned Rust 1.82.0 toolchain into `.fovik-build/`. This is a large
download and requires several GiB of free space. Later runs reuse and verify
the existing checkouts.

Useful overrides:

```bash
FOVIK_JOBS=16 FOVIK_OUTPUT=/path/to/Fovik-Kernel-local.zip ./tools/build.sh
FOVIK_BUILD_ROOT=/path/to/build-root ./tools/build.sh
FOVIK_RUST_DIR=/path/to/rust ./tools/build.sh
FOVIK_CONFIG_ONLY=1 ./tools/build.sh
```

The first build copies `metadata/final.config` into an absent output tree.
Maintainers can edit the checked-out source under `.fovik-build/source` and
the active `.fovik-build/out/.config`, then rebuild. Remove the active
`.config` file to reset it from `metadata/final.config`. The bootstrap keeps
existing source changes after the initial patch.

To verify an already prepared tree without network access:

```bash
python3 -B tools/bootstrap.py --check-only
```

The recorded ZIP hash was produced with WSL Python 3.14.10 and zlib 1.3.2.
Windows Python uses zlib-ng, which can produce a different compressed byte
stream from the same payload. Build releases in WSL or Linux.

Kernel-derived changes retain the upstream GPL-2.0 terms in `COPYING`.
AnyKernel3 components retain the terms in `anykernel/LICENSE`.

