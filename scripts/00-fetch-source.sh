#!/usr/bin/env bash
# 00 — fetch the pinned ungoogled-chromium tooling + Chromium source, then prune binaries.
# Run on a capable Linux host. Produces a pruned, vanilla Chromium 158 source tree.
#
#   WORK   working dir (default: ~/clearcote-build)
set -euo pipefail
WORK="${WORK:-$HOME/clearcote-build}"
UG_TAG="158.0.8127.107-1"        # ungoogled-chromium tag -> pins Chromium 158.0.8127.107 (commit 643d2e496b5d3ba60edac287e2fd9a04c8d08dbf)
UGW_TAG="158.0.8127.107-1.1"     # ungoogled-chromium-windows overlay tag (commit 1beacf7de96951ea34d370a499b95a21ac31292e)
mkdir -p "$WORK"; cd "$WORK"

# pinned tooling (the exact tags this release was built from)
[ -d ungoogled-chromium ] || git clone https://github.com/ungoogled-software/ungoogled-chromium.git
git -C ungoogled-chromium fetch --tags --quiet
git -C ungoogled-chromium -c advice.detachedHead=false checkout "$UG_TAG"

[ -d ungoogled-chromium-windows ] || git clone https://github.com/ungoogled-software/ungoogled-chromium-windows.git
git -C ungoogled-chromium-windows fetch --tags --quiet
git -C ungoogled-chromium-windows -c advice.detachedHead=false checkout "$UGW_TAG"

# retrieve + unpack the exact Chromium source the tag pins (~1.5 GB download, ~10 GB unpacked)
mkdir -p download_cache build
python3 ungoogled-chromium/utils/downloads.py retrieve -c download_cache -i ungoogled-chromium/downloads.ini
python3 ungoogled-chromium/utils/downloads.py unpack  -c download_cache -i ungoogled-chromium/downloads.ini -- build/src

# prune non-source binaries (ungoogled list)
python3 ungoogled-chromium/utils/prune_binaries.py build/src ungoogled-chromium/pruning.list

# Windows-only sub-DEPS (DEPS `condition: 'checkout_win'`) that downloads.py does NOT fetch —
# the build needs these or gn gen / link fails. Clone the exact pinned revisions.
CGIT="https://chromium.googlesource.com"
fetch_dep() { # url  rev  dest(relative to build/src)
  local url="$1" rev="$2" dest="build/src/$3"
  if [ ! -e "$dest/.clearcote-pinned" ]; then
    rm -rf "$dest"; git clone --quiet "$url" "$dest"
    git -C "$dest" -c advice.detachedHead=false checkout --quiet "$rev"
    touch "$dest/.clearcote-pinned"
  fi
}
fetch_dep "$CGIT/external/github.com/microsoft/webauthn.git"        ef82c157125a0490e05f6ea82a7adb1b8e1bad08 third_party/microsoft_webauthn/src
fetch_dep "$CGIT/external/github.com/microsoft/DirectX-Headers.git" 07b94cba474be6cdfd934febdbd0b21ca0524187 third_party/microsoft_dxheaders/src
fetch_dep "$CGIT/external/github.com/microsoft/multimedia-redirection.git" 8b1d8893d126547309f1bab8d8232418aa7c7109 third_party/microsoft_multimedia_redirection/src

echo "OK: pruned Chromium 158 source + win sub-DEPS at $WORK/build/src"
echo "next -> scripts/01-apply-patches.sh   (patch series: ungoogled base + windows overlay + clearcote fingerprint; see patches/ and docs/BUILDING.md)"
