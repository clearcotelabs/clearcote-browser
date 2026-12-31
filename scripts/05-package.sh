#!/usr/bin/env bash
# 05 — package the built browser into a distributable archive:
#       windows -> clearcote-<V>-windows-x64.zip  (chrome.exe + DLLs + VC++ runtime)
#       linux   -> clearcote-<V>-linux-x64.tar.xz (chrome + chrome-sandbox + .so/.pak/…)
# The signing + checksum + GitHub-release steps live in docs/RELEASING.md.
#
#   TARGET  windows | linux   (default: windows)
#   WORK    working dir (default: ~/clearcote-build)
#   V       Chromium version for the asset name (default: 159.0.8154.112)
set -euo pipefail
TARGET="${TARGET:-windows}"
WORK="${WORK:-$HOME/clearcote-build}"
SRC="$WORK/build/src"; OUT="${OUT:-$SRC/out/Default}"   # override OUT for a Linux build in out/Linux
DIST="$WORK/dist"; mkdir -p "$DIST"
V="${V:-159.0.8154.112}"

if [ "$TARGET" = "windows" ]; then
  ASSET="clearcote-$V-windows-x64.zip"
  cd "$OUT"; rm -f "$DIST/$ASSET"
  # NOTE: *.manifest (the SxS version-assembly manifest, e.g. 159.0.8154.112.manifest) is
  # REQUIRED at the archive root — without it chrome.exe fails to start with "the side-by-side
  # configuration is incorrect" (surfaced as `spawn UNKNOWN` via Playwright). Do not drop it.
  zip -r "$DIST/$ASSET" \
    chrome.exe chrome.dll chrome_elf.dll chrome_wer.dll \
    *.manifest \
    *.pak *.bin *.dat *.json locales \
    libEGL.dll libGLESv2.dll d3dcompiler_47.dll \
    vk_swiftshader.dll vulkan-1.dll VkICD_mock_icd.dll VkLayer_khronos_validation.dll
  # DXC pair (WebGPU shader-f16 / subgroups). A build with dawn_use_built_dxc = true must ship both
  # dxcompiler.dll (built) and dxil.dll (Microsoft's signed validator, from the toolchain's Windows
  # SDK); a build without it ships neither. Refuse a package that would be FXC-only by accident.
  if grep -Eq '^[[:space:]]*dawn_use_built_dxc[[:space:]]*=[[:space:]]*true' "$OUT/args.gn"; then
    DXIL_SRC="${DXIL_SRC:-$(ls "$WORK/wintoolchain/Windows Kits/10/bin/"*/x64/dxil.dll 2>/dev/null | sort -V | tail -1)}"
    [ -f "$OUT/dxcompiler.dll" ] || { echo "ERROR: DXC is on but $OUT/dxcompiler.dll was not built"; rm -f "$DIST/$ASSET"; exit 1; }
    [ -n "$DXIL_SRC" ] && [ -f "$DXIL_SRC" ] || { echo "ERROR: DXC is on but dxil.dll was not found (set DXIL_SRC)"; rm -f "$DIST/$ASSET"; exit 1; }
    zip -j "$DIST/$ASSET" "$OUT/dxcompiler.dll" "$DXIL_SRC"
    echo "DXC: dxcompiler.dll (built) + dxil.dll ($DXIL_SRC, sha256 $(sha256sum "$DXIL_SRC" | cut -c1-16)...)"
  else
    echo "DXC: off in args.gn - no dxcompiler.dll / dxil.dll in the package"
  fi
  # Bundle the VC++ 2015-2022 runtime so chrome.exe launches on a clean Windows 10/11 box.
  if [ -d "$WORK/vcredist" ]; then
    ( cd "$WORK/vcredist" && zip -j "$DIST/$ASSET" \
        concrt140.dll msvcp140.dll ucrtbase.dll vcruntime140.dll vcruntime140_1.dll )
  else
    echo "WARN: $WORK/vcredist not found — VC++ runtime NOT bundled; chrome.exe may not launch on a clean box."
  fi
  # Authenticode-sign the PE files we build (SIGN=1; off by default - no cert, no change in
  # behaviour). Chromium's own output is left untouched: signing in out/Default would dirty the
  # tree and churn the next incremental build, so the files are signed in a staging copy and
  # zipped back over the unsigned entries at the archive root (zip replaces same-named entries).
  # The six MSVC/SDK redistributables bundled above are already Microsoft-signed and are
  # deliberately NOT listed here. Needs jsign 7.x + a JRE on the signing host; only the keystore
  # flags change if the cert moves from Azure Artifact Signing to a CA-issued cert in a cloud HSM.
  if [ "${SIGN:-0}" = "1" ]; then
    : "${AZ_TENANT:?SIGN=1 needs AZ_TENANT}" "${AZ_CLIENT_ID:?SIGN=1 needs AZ_CLIENT_ID}"
    : "${AZ_CLIENT_SECRET:?SIGN=1 needs AZ_CLIENT_SECRET}"
    : "${SIGN_ENDPOINT:?SIGN=1 needs SIGN_ENDPOINT}" "${SIGN_ALIAS:?SIGN=1 needs SIGN_ALIAS}"
    PE_FILES="chrome.exe chrome.dll chrome_elf.dll chrome_wer.dll libEGL.dll libGLESv2.dll vk_swiftshader.dll vulkan-1.dll VkICD_mock_icd.dll VkLayer_khronos_validation.dll"
    SIGNDIR="$DIST/sign-windows-x64"; rm -rf "$SIGNDIR"; mkdir -p "$SIGNDIR"
    cp -a $PE_FILES "$SIGNDIR/"
    SIGN_TOKEN="$(curl -fsS -X POST "https://login.microsoftonline.com/$AZ_TENANT/oauth2/v2.0/token" -d grant_type=client_credentials -d "client_id=$AZ_CLIENT_ID" --data-urlencode "client_secret=$AZ_CLIENT_SECRET" -d 'scope=https://codesigning.azure.net/.default' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')"
    jsign --storetype TRUSTEDSIGNING --keystore "$SIGN_ENDPOINT" --storepass "$SIGN_TOKEN" --alias "$SIGN_ALIAS" --replace "$SIGNDIR"/*.exe "$SIGNDIR"/*.dll
    zip -j "$DIST/$ASSET" "$SIGNDIR"/*
    echo "  Authenticode: signed + replaced $(ls -1 "$SIGNDIR" | wc -l) PE files in $ASSET"
    rm -rf "$SIGNDIR"
  fi
  INNER="chrome.exe"
else
  # --- Linux: deterministic tar.xz of the deployed-file set (from chrome/installer/linux) ---
  ASSET="clearcote-$V-linux-x64.tar.xz"
  STAGE="$DIST/stage-linux-x64"; rm -rf "$STAGE"; mkdir -p "$STAGE/locales" "$STAGE/lib"
  copy_in() { [ -e "$OUT/$1" ] && { mkdir -p "$STAGE/$(dirname "$1")"; cp -a "$OUT/$1" "$STAGE/$1"; } || \
              { [ "${2:-}" = req ] && { echo "FATAL: missing $1"; exit 1; } || echo "  (skip: $1)"; }; }
  for f in chrome chrome_crashpad_handler icudtl.dat resources.pak; do copy_in "$f" req; done
  cp -a "$OUT/chrome_sandbox" "$STAGE/chrome-sandbox"    # installer renames + setuid-4755 at install
  for f in libEGL.so libGLESv2.so libvulkan.so.1 libvk_swiftshader.so vk_swiftshader_icd.json \
           chrome_100_percent.pak chrome_200_percent.pak v8_context_snapshot.bin snapshot_blob.bin; do
    copy_in "$f"; done
  copy_in "lib/libc++.so"
  [ -d "$OUT/locales" ] && find "$OUT/locales" -maxdepth 1 -name '*.pak' -exec cp -a {} "$STAGE/locales/" \;
  [ -e "$STAGE/v8_context_snapshot.bin" ] || [ -e "$STAGE/snapshot_blob.bin" ] || { echo "FATAL: no snapshot blob"; exit 1; }
  # strip to release size + set perms (chrome-sandbox ships 0755; setuid can't survive a user-extracted tar)
  strip "$STAGE/chrome" "$STAGE/chrome_crashpad_handler" 2>/dev/null || true
  find "$STAGE" -type f \( -name '*.so' -o -name '*.so.*' \) -exec strip {} \; 2>/dev/null || true
  chmod 0755 "$STAGE/chrome" "$STAGE/chrome-sandbox" "$STAGE/chrome_crashpad_handler"
  find "$STAGE" -type f \( -name '*.pak' -o -name '*.dat' -o -name '*.bin' -o -name '*.json' \) -exec chmod 0644 {} +
  # Bundle the metric-compatible font clones + the self-contained fontconfig template. The SDK
  # points FONTCONFIG_FILE at it on Linux launch so Segoe UI/Arial/Times/... resolve to their
  # clones on bare servers/containers (no host fonts). See assets/fonts/ATTRIBUTION.md.
  FONTS_SRC="${FONTS_SRC:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/assets/fonts}"
  if [ -d "$FONTS_SRC" ] && ls "$FONTS_SRC"/*.ttf >/dev/null 2>&1; then
    mkdir -p "$STAGE/fonts"
    # .ttf + .otf (Comic Neue / Inconsolata ship as OpenType/CFF; fontconfig reads both)
    cp -a "$FONTS_SRC"/*.ttf "$FONTS_SRC/fonts.conf.template" "$STAGE/fonts/"
    ls "$FONTS_SRC"/*.otf >/dev/null 2>&1 && cp -a "$FONTS_SRC"/*.otf "$STAGE/fonts/"
    [ -e "$FONTS_SRC/ATTRIBUTION.md" ] && cp -a "$FONTS_SRC/ATTRIBUTION.md" "$STAGE/fonts/"
    find "$STAGE/fonts" -type f -exec chmod 0644 {} +
    echo "  bundled $(ls "$STAGE/fonts"/*.ttf "$STAGE/fonts"/*.otf 2>/dev/null | wc -l) font clones + fonts.conf.template"
  else
    echo "WARN: $FONTS_SRC has no fonts — NOT bundled; Segoe UI/Arial may be absent on bare Linux."
  fi
  rm -f "$DIST/$ASSET"
  ( cd "$STAGE" && tar --sort=name --owner=root:0 --group=root:0 --mtime=@0 -cf - . ) | xz -9 -T0 > "$DIST/$ASSET"
  INNER="chrome"
  CHROME_HASH="$(sha256sum "$STAGE/chrome" | awk '{print $1}')"
  rm -rf "$STAGE"
fi

cd "$DIST"
ARCH_HASH="$(sha256sum "$ASSET" | awk '{print $1}')"
printf '%s  %s\n' "$ARCH_HASH" "$ASSET" | tee "$ASSET.sha256"
# aggregate SHA256SUMS.txt: the archive line + the inner-binary line (chrome.exe / chrome)
# The inner-binary hash MUST describe the file that is IN the archive, never $OUT/$INNER: any
# step that rewrites the binary after the build (Authenticode signing, SIGN=1 above) leaves $OUT
# holding the unsigned original, and publishing that hash silently breaks VERIFY.md step 2 and
# the SDK's exeSha256 pin. Reading it back out of the zip is also exactly the check VERIFY.md
# tells users to run.
if [ "$TARGET" = "linux" ]; then
  printf '%s  %s\n%s  %s\n' "$ARCH_HASH" "$ASSET" "$CHROME_HASH" "$INNER" > SHA256SUMS.txt
else
  INNER_HASH="$(unzip -p "$ASSET" "$INNER" | sha256sum | awk '{print $1}')"
  [ "$INNER_HASH" != "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" ] || { echo "FATAL: $INNER is empty or absent inside $ASSET"; exit 1; }
  printf '%s  %s\n%s  %s\n' "$ARCH_HASH" "$ASSET" "$INNER_HASH" "$INNER" > SHA256SUMS.txt
fi
echo "OK: $DIST/$ASSET — now verify + GPG-sign SHA256SUMS.txt + publish per docs/RELEASING.md"
