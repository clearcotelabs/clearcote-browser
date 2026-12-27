#!/usr/bin/env bash
# 02 — install host build deps, fetch Chromium's toolchain (clang/lld, rust, sysroot, node)
# and the other prebuilt build tools. The same clang/lld is also the cross-compiler for the Windows target.
# Run AFTER patches are applied. Idempotent.
#
#   WORK             working dir (default: ~/clearcote-build)
#   SKIP_BUILD_DEPS  1 = do not install system packages (they are already present)
set -euo pipefail
WORK="${WORK:-$HOME/clearcote-build}"
REPO="${REPO:-$(cd "$(dirname "$0")/.." && pwd)}"
SRC="$WORK/build/src"
UG="$WORK/ungoogled-chromium"
cd "$SRC"

# System packages Chromium needs (Debian/Ubuntu). On other distros install the equivalents.
# Run with sudo if you are not root.
[ "${SKIP_BUILD_DEPS:-0}" = "1" ] || python3 build/install-build-deps.py --no-prompt \
  || sudo python3 build/install-build-deps.py --no-prompt \
  || echo "warn: install-build-deps did not complete — ensure host build packages are present"

# If the patch stage applied ungoogled "domain substitution", REVERT it before any network
# fetch: it rewrites the toolchain download URLs (e.g. commondatastorage.googleapis.com) and
# breaks clang/rust fetching. Safe to run even if it was never applied.
CACHE="$WORK/build/domsubcache.tar.gz"
if [ -f "$CACHE" ]; then
  echo "reverting domain substitution before toolchain fetch"
  python3 "$UG/utils/domain_substitution.py" revert -c "$CACHE" "$SRC" || echo "warn: domsub revert"
fi

# Chromium clang/lld (host + Windows cross). The stub .gclient makes update.py also fetch the
# Windows compiler runtime.
[ -f "$WORK/build/.gclient" ] || printf 'solutions = [{"name": "src", "url": "https://chromium.googlesource.com/chromium/src.git", "managed": False}]\ntarget_os = ["win"]\n' > "$WORK/build/.gclient"
python3 tools/clang/scripts/update.py

# Rust — args.gn sets rust_sysroot_absolute="" so std is built from source; prebuilt rustc/std
# are still fetched here.
python3 tools/rust/update_rust.py || echo "warn: rust fetch (continuing)"

# amd64 sysroot for host-side tooling
python3 build/linux/sysroot_scripts/install-sysroot.py --arch=amd64 || echo "warn: sysroot (continuing)"

# Host node (normally pulled by gclient runhooks; we don't run gclient, so fetch it directly).
# NB: update_node_binaries is a SHELL script, not python — invoke it directly.
chmod +x third_party/node/update_node_binaries 2>/dev/null || true
third_party/node/update_node_binaries

# The tools a gclient checkout would download: gn, ninja, libclang, TypeScript, esbuild, Go, rc, ...
# Versions and hashes come from the source tree's own DEPS.
python3 "$REPO/scripts/fetch_build_tools.py" "$SRC"
install -D "$SRC/buildtools/linux64/gn" "$WORK/bin/gn"

echo "OK: host toolchain ready; gn -> $WORK/bin/gn ($("$WORK/bin/gn" --version))"
