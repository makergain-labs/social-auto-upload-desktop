#!/usr/bin/env bash
# Build a single-architecture native macOS Sadou.app (arm64 or x86_64)
# targeting macOS 14.0+ (Sonoma+; covers all Apple Silicon & 2018+ Intel Macs).

set -euo pipefail

ARCH=""
VERSION="0.1.0"
BUILD_NUMBER=""
BUILT_AT=""
SKIP_FRONTEND=0
CREATE_DMG=0
NO_ENGINE=0
PYTHON_ARCHIVE=""
MAX_DRIVER_MACOS="${SADOU_DRIVER_MAX_MIN_MACOS:-${SAU_DRIVER_MAX_MIN_MACOS:-14.0}}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --arch) ARCH="$2"; shift 2 ;;
        --version) VERSION="$2"; shift 2 ;;
        --build-number) BUILD_NUMBER="$2"; shift 2 ;;
        --built-at) BUILT_AT="$2"; shift 2 ;;
        --python-archive) PYTHON_ARCHIVE="$2"; shift 2 ;;
        --max-driver-macos) MAX_DRIVER_MACOS="$2"; shift 2 ;;
        --skip-frontend) SKIP_FRONTEND=1; shift ;;
        --no-engine) NO_ENGINE=1; shift ;;
        --create-dmg) CREATE_DMG=1; shift ;;
        -h|--help)
            echo "Usage: bash packaging/macos/build_native_app.sh --arch arm64|x86_64 --version <ver> [--build-number <n>] [--built-at <iso>] [--python-archive <tar.gz>] [--max-driver-macos <ver>] [--skip-frontend] [--no-engine] [--create-dmg]"
            exit 0
            ;;
        *) echo "Unknown argument: $1" >&2; exit 1 ;;
    esac
done

CLEAN_VERSION="${VERSION#v}"
CLEAN_VERSION="${CLEAN_VERSION#V}"

[[ "$(uname -s)" == "Darwin" ]] || { echo "[ERROR] Must run on macOS" >&2; exit 1; }
[[ "$ARCH" == "arm64" || "$ARCH" == "x86_64" ]] || { echo "[ERROR] --arch must be arm64 or x86_64" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
EMBEDDED_DIR="$REPO_ROOT/desktop/src-tauri/resources/embedded-python"
APP_NAME="Sadou"
BUNDLE_ID="com.makergain.sadou"
export MACOSX_DEPLOYMENT_TARGET="14.0"

TMP_BUILD_DIR="$(mktemp -d "${TMPDIR:-/tmp}/sadou-mac-build.XXXXXX")"
trap 'rm -rf "$TMP_BUILD_DIR"' EXIT

plist_set_string() {
    local plist="$1"
    local key="$2"
    local value="$3"
    /usr/libexec/PlistBuddy -c "Set :${key} ${value}" "$plist" >/dev/null 2>&1 \
        || /usr/libexec/PlistBuddy -c "Add :${key} string ${value}" "$plist" >/dev/null
}

if [[ "$ARCH" == "arm64" ]]; then
    PY_TARGET="macos-arm64"
    RUST_TARGET="aarch64-apple-darwin"
else
    PY_TARGET="macos-x86_64"
    RUST_TARGET="x86_64-apple-darwin"
fi

echo "==> [1/5] Preparing trimmed embedded Python ($PY_TARGET)"
PY_ARGS=(
    --target "$PY_TARGET"
    --output "$EMBEDDED_DIR"
    --backend "$REPO_ROOT/backend"
)
if [[ -n "$PYTHON_ARCHIVE" ]]; then
    PY_ARGS+=(--archive "$PYTHON_ARCHIVE")
fi
if [[ "$NO_ENGINE" -eq 1 ]]; then
    PY_ARGS+=(--no-engine)
fi
python3 "$REPO_ROOT/packaging/build_embedded_python.py" "${PY_ARGS[@]}"

HOST_ARCH="$(uname -m)"
EMBEDDED_PY="$EMBEDDED_DIR/bin/python3"
if [[ "$HOST_ARCH" == "$ARCH" || ( "$HOST_ARCH" == "arm64" && "$ARCH" == "x86_64" ) ]]; then
    PYTHONNOUSERSITE=1 "$EMBEDDED_PY" -c 'import sadou, sadou.daemon, sadou.cli, sadou.mcp_server'
    echo "[OK] Embedded Python sadou import self-test passed (arch=$ARCH)"
else
    echo "[WARN] Skipping live sadou import self-test on host arch $HOST_ARCH for target $ARCH"
fi

if [[ "$NO_ENGINE" -eq 0 ]]; then
    echo "==> [1b/5] Auditing upstream patchright driver for macOS <= $MAX_DRIVER_MACOS compatibility"
    PATCHRIGHT_DRIVER_NODE=""
    for candidate in "$EMBEDDED_DIR"/lib/python*/site-packages/patchright/driver/node; do
        if [[ -f "$candidate" ]]; then
            PATCHRIGHT_DRIVER_NODE="$candidate"
            break
        fi
    done
    [[ -n "$PATCHRIGHT_DRIVER_NODE" ]] || {
        echo "[ERROR] patchright/driver/node not found inside $EMBEDDED_DIR" >&2
        exit 1
    }

    rm -rf "$(dirname "$PATCHRIGHT_DRIVER_NODE")/package/.local-browsers"

    python3 "$SCRIPT_DIR/audit_native_app.py" "$EMBEDDED_DIR" "$ARCH" \
        --driver-only \
        --require-driver \
        --max-driver-macos "$MAX_DRIVER_MACOS"

    if [[ "$HOST_ARCH" == "$ARCH" || ( "$HOST_ARCH" == "arm64" && "$ARCH" == "x86_64" ) ]]; then
        PYTHONNOUSERSITE=1 "$EMBEDDED_PY" -c \
            'from patchright.sync_api import sync_playwright; p = sync_playwright().start(); assert p.chromium.name == "chromium"; p.stop()'
        echo "[OK] Patchright driver self-test passed: Node $("$PATCHRIGHT_DRIVER_NODE" --version) (arch=$ARCH, minos<=$MAX_DRIVER_MACOS)"
    else
        echo "[WARN] Skipping live patchright self-test on host arch $HOST_ARCH for target $ARCH"
    fi
fi

if [[ -z "$BUILD_NUMBER" ]]; then
    BUILD_NUMBER="$(git -C "$REPO_ROOT" rev-list --count HEAD 2>/dev/null || echo 0)"
fi
if [[ -z "$BUILT_AT" ]]; then
    BUILT_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
fi
python3 - "$EMBEDDED_DIR/build-meta.json" "$CLEAN_VERSION" "$BUILD_NUMBER" "$BUILT_AT" <<'PY'
import json, sys
from pathlib import Path
out, version, build_number, built_at = sys.argv[1:]
clean_ver = version.lstrip("vV")
channel = "beta" if "-" in clean_ver else "stable"
Path(out).write_text(
    json.dumps(
        {
            "version": clean_ver,
            "build_number": int(build_number),
            "built_at": built_at,
            "channel": channel,
        },
        indent=2,
    ) + "\n",
    encoding="utf-8",
)
PY

if [[ "$SKIP_FRONTEND" -eq 0 ]]; then
    # "tauri build" runs "npm run build" itself (beforeBuildCommand), so only install here.
    echo "==> [2/5] Installing React 19 frontend dependencies"
    npm ci --prefix "$REPO_ROOT/desktop" --no-audit --no-fund
else
    echo "==> [2/5] Skipping frontend dependency install (--skip-frontend)"
fi

echo "==> [3/5] Building Tauri v2 native app ($RUST_TARGET)"
if ! command -v cargo >/dev/null 2>&1; then
    echo "[ERROR] Rust toolchain (cargo) not found. Install it from https://rustup.rs and retry." >&2
    exit 1
fi
if command -v rustup >/dev/null 2>&1; then
    rustup target add "$RUST_TARGET"
fi
TAURI_BUILD_ARGS=(build --target "$RUST_TARGET" --bundles app)
if [[ "$CLEAN_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
    TMP_TAURI_CFG="$TMP_BUILD_DIR/tauri-version.json"
    python3 - "$TMP_TAURI_CFG" "$CLEAN_VERSION" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({"version": sys.argv[2]}), encoding="utf-8")
PY
    TAURI_BUILD_ARGS+=(--config "$TMP_TAURI_CFG")
fi
(
    cd "$REPO_ROOT/desktop"
    npx --yes @tauri-apps/cli@2 "${TAURI_BUILD_ARGS[@]}"
)

APP_BUNDLE="$REPO_ROOT/desktop/src-tauri/target/$RUST_TARGET/release/bundle/macos/${APP_NAME}.app"
[[ -d "$APP_BUNDLE" ]] || { echo "[ERROR] Expected app bundle not found: $APP_BUNDLE" >&2; exit 1; }

# Write VERSION and synchronize Info.plist metadata BEFORE auditing and signing.
printf '%s\n' "$CLEAN_VERSION" > "$APP_BUNDLE/Contents/Resources/VERSION"
INFO_PLIST="$APP_BUNDLE/Contents/Info.plist"
plist_set_string "$INFO_PLIST" "CFBundleShortVersionString" "$CLEAN_VERSION"
if [[ "$BUILD_NUMBER" =~ ^[0-9]+$ && "$BUILD_NUMBER" -gt 0 ]]; then
    plist_set_string "$INFO_PLIST" "CFBundleVersion" "$BUILD_NUMBER"
else
    plist_set_string "$INFO_PLIST" "CFBundleVersion" "$CLEAN_VERSION"
fi
plist_set_string "$INFO_PLIST" "CFBundleName" "$APP_NAME"
plist_set_string "$INFO_PLIST" "CFBundleDisplayName" "$APP_NAME"
plist_set_string "$INFO_PLIST" "LSMinimumSystemVersion" "14.0"

echo "==> [4/5] Auditing Mach-O architecture, identity, driver compatibility, and secret hygiene"
AUDIT_ARGS=(
    "$APP_BUNDLE" "$ARCH"
    --expected-version "$CLEAN_VERSION"
    --expected-bundle-id "$BUNDLE_ID"
    --expected-name "$APP_NAME"
    --max-driver-macos "$MAX_DRIVER_MACOS"
)
if [[ "$NO_ENGINE" -eq 1 ]]; then
    AUDIT_ARGS+=(--skip-driver-macos-check)
fi
python3 "$SCRIPT_DIR/audit_native_app.py" "${AUDIT_ARGS[@]}"

IDENTITY="${APPLE_SIGNING_IDENTITY:-${MAC_CODESIGN_IDENTITY:-}}"
if [[ -n "$IDENTITY" ]]; then
    echo "==> [5/5] Deep inside-out signing"
    APPLE_SIGNING_IDENTITY="$IDENTITY" bash "$SCRIPT_DIR/sign_app.sh" "$APP_BUNDLE"
else
    echo "==> [5/5] No APPLE_SIGNING_IDENTITY set; skipping Developer ID signing"
fi

DIST_DIR="$SCRIPT_DIR/dist/$ARCH"
mkdir -p "$DIST_DIR"
ZIP_OUT="$DIST_DIR/mac-app-$ARCH.zip"
rm -f "$ZIP_OUT"
ditto -c -k --sequesterRsrc --keepParent "$APP_BUNDLE" "$ZIP_OUT"
python3 "$SCRIPT_DIR/validate_app_archive.py" "$ZIP_OUT" --app-name "${APP_NAME}.app"
echo "[OK] Native archive ready: $ZIP_OUT"

if [[ "$CREATE_DMG" -eq 1 ]]; then
    DMG_OUT="$DIST_DIR/Sadou-mac-$ARCH-$CLEAN_VERSION.dmg"
    rm -f "$DMG_OUT"
    hdiutil create -volname "$APP_NAME" -srcfolder "$APP_BUNDLE" -ov -format UDZO "$DMG_OUT"
    echo "[OK] DMG ready: $DMG_OUT"
fi
