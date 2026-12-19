#!/usr/bin/env bash
# Build a single-architecture native macOS 撒豆自动投稿.app (arm64 or x86_64)
# targeting macOS 11.0+ (covers all Apple Silicon & modern Intel Macs).

set -euo pipefail

ARCH=""
VERSION="0.1.0"
SKIP_FRONTEND=0
CREATE_DMG=0
NO_ENGINE=0
PYTHON_ARCHIVE=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --arch) ARCH="$2"; shift 2 ;;
        --version) VERSION="$2"; shift 2 ;;
        --python-archive) PYTHON_ARCHIVE="$2"; shift 2 ;;
        --skip-frontend) SKIP_FRONTEND=1; shift ;;
        --no-engine) NO_ENGINE=1; shift ;;
        --create-dmg) CREATE_DMG=1; shift ;;
        -h|--help)
            echo "Usage: bash packaging/macos/build_native_app.sh --arch arm64|x86_64 --version <ver> [--python-archive <tar.gz>] [--skip-frontend] [--no-engine] [--create-dmg]"
            exit 0
            ;;
        *) echo "Unknown argument: $1" >&2; exit 1 ;;
    esac
done

[[ "$(uname -s)" == "Darwin" ]] || { echo "[ERROR] Must run on macOS" >&2; exit 1; }
[[ "$ARCH" == "arm64" || "$ARCH" == "x86_64" ]] || { echo "[ERROR] --arch must be arm64 or x86_64" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
export MACOSX_DEPLOYMENT_TARGET="11.0"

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
    --output "$REPO_ROOT/desktop/src-tauri/resources/embedded-python"
    --backend "$REPO_ROOT/backend"
)
if [[ -n "$PYTHON_ARCHIVE" ]]; then
    PY_ARGS+=(--archive "$PYTHON_ARCHIVE")
fi
if [[ "$NO_ENGINE" -eq 1 ]]; then
    PY_ARGS+=(--no-engine)
fi
python3 "$REPO_ROOT/packaging/build_embedded_python.py" "${PY_ARGS[@]}"

if [[ "$SKIP_FRONTEND" -eq 0 ]]; then
    echo "==> [2/5] Building React 19 frontend"
    npm ci --prefix "$REPO_ROOT/desktop" --no-audit --no-fund
    npm run --prefix "$REPO_ROOT/desktop" build
else
    echo "==> [2/5] Skipping frontend build (--skip-frontend)"
fi

echo "==> [3/5] Building Tauri v2 native app ($RUST_TARGET)"
if ! command -v cargo >/dev/null 2>&1; then
    echo "[ERROR] Rust toolchain (cargo) not found. Install it from https://rustup.rs and retry." >&2
    exit 1
fi
if command -v rustup >/dev/null 2>&1; then
    rustup target add "$RUST_TARGET"
fi
(
    cd "$REPO_ROOT/desktop"
    npx --yes @tauri-apps/cli@2 build --target "$RUST_TARGET" --bundles app
)

APP_BUNDLE="$REPO_ROOT/desktop/src-tauri/target/$RUST_TARGET/release/bundle/macos/撒豆自动投稿.app"
[[ -d "$APP_BUNDLE" ]] || { echo "[ERROR] Expected app bundle not found: $APP_BUNDLE" >&2; exit 1; }

printf '%s\n' "$VERSION" > "$APP_BUNDLE/Contents/Resources/VERSION"

echo "==> [4/5] Auditing Mach-O architecture and secret hygiene"
python3 "$SCRIPT_DIR/audit_native_app.py" "$APP_BUNDLE" "$ARCH"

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
echo "[OK] Native archive ready: $ZIP_OUT"

if [[ "$CREATE_DMG" -eq 1 ]]; then
    DMG_OUT="$DIST_DIR/Sadou-mac-$ARCH-$VERSION.dmg"
    rm -f "$DMG_OUT"
    hdiutil create -volname "撒豆自动投稿" -srcfolder "$APP_BUNDLE" -ov -format UDZO "$DMG_OUT"
    echo "[OK] DMG ready: $DMG_OUT"
fi
