#!/bin/bash
# Host build only. The generated firmware is not yet qualified for device boot.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 tools/prepare_uefi.py "$@"
docker build --platform=linux/arm64 -t iosduo-uefi-builder -f tools/Dockerfile.uefi tools
build_runtime=$(mktemp -d "${TMPDIR:-/tmp}/iosduo-uefi.XXXXXX")
cleanup_build() {
  if [ -s "$build_runtime/container.cid" ]; then
    build_container=$(cat "$build_runtime/container.cid")
    if [[ "$build_container" =~ ^[a-f0-9]{64}$ ]]; then
      docker rm -f "$build_container" >/dev/null 2>&1 || true
    fi
  fi
  rm -f "$build_runtime/container.cid"
  rmdir "$build_runtime"
}
trap cleanup_build EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
docker run --rm --platform=linux/arm64 --network=none \
  --cidfile "$build_runtime/container.cid" -e "JOBS=${JOBS:-6}" -e "BASETOOLS_JOBS=${JOBS:-4}" \
  -v "$PWD/.cache/mu-andromeda-2601:/work" iosduo-uefi-builder bash -c '
set -e
export WORKSPACE=/work
export EDK_TOOLS_PATH=/work/MU_BASECORE/BaseTools
export PYTHON_COMMAND=python3
export PACKAGES_PATH=/work/Platforms:/work/MU_BASECORE:/work/Common/MU:/work/Common/MU_OEM_SAMPLE:/work/Binaries:/work/Silicon/QC/Sm8150:/work/Common/MU_TIANO:/work/Silicon/Arm/MU_TIANO
export CLANGPDB_AARCH64_PREFIX=aarch64-linux-gnu-
make -C MU_BASECORE/BaseTools/Source/C -j"$BASETOOLS_JOBS"
mkdir -p Conf
source MU_BASECORE/BaseTools/BuildEnv
build -a AARCH64 -t CLANGPDB -b DEBUG -p Duo1RamPkg/Duo1Ram.dsc -n "$JOBS"
make -B -C BootShim UEFI_BASE=0x9FC00000 UEFI_SIZE=0x00300000
'
# The OpenDuet pre-stage is checked by its own packager (tools/duet_stage.py).
[[ " $* " == *" --duet "* ]] || python3 tools/check_uefi.py "$@"
