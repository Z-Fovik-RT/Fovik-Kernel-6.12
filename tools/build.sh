#!/usr/bin/env bash
set -euo pipefail

repository="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
build_root="${FOVIK_BUILD_ROOT:-$repository/.fovik-build}"
rust_dir="${FOVIK_RUST_DIR:-$build_root/rust}"
output="${FOVIK_OUTPUT:-$build_root/Fovik-Kernel-6.12-local.zip}"

bootstrap_args=(--root "$build_root")
if [[ -n "${FOVIK_RUST_DIR:-}" ]]; then
    bootstrap_args+=(--rust-dir "$FOVIK_RUST_DIR")
fi
python3 -B "$repository/tools/bootstrap.py" "${bootstrap_args[@]}"

build_args=(
    --source "$build_root/source"
    --workspace "$build_root/workspace"
    --rust "$rust_dir"
    --out "$build_root/out"
)
if [[ -n "${FOVIK_JOBS:-}" ]]; then
    build_args+=(--jobs "$FOVIK_JOBS")
fi
if [[ "${FOVIK_CONFIG_ONLY:-0}" == "1" ]]; then
    build_args+=(--config-only)
fi

python3 -B "$repository/build.py" "${build_args[@]}"
if [[ "${FOVIK_CONFIG_ONLY:-0}" == "1" ]]; then
    exit 0
fi

python3 -B "$repository/pack.py" \
    "$build_root/out/arch/arm64/boot/Image" \
    --build-info "$build_root/out/build.json" \
    --output "$output"
