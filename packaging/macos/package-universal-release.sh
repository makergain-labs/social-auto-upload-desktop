#!/usr/bin/env bash
# =====================================================================
# Sadou — Universal macOS PKG Packager (Intel x86_64 + arm64)
#
# Stores both native signed .app bundles as ordinary ZIP archives so
# PackageKit never generates <relocate> metadata. At install time,
# postinstall detects hardware via sysctl and atomically installs only
# the matching native app while preserving ~/.sadou (and legacy ~/.sau-desktop).
# =====================================================================

set -euo pipefail

VERSION=""
INTEL_APP=""
ARM64_APP=""
INTEL_ZIP=""
ARM64_ZIP=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version) VERSION="$2"; shift 2 ;;
        --intel-app) INTEL_APP="$2"; shift 2 ;;
        --arm64-app) ARM64_APP="$2"; shift 2 ;;
        --intel-zip) INTEL_ZIP="$2"; shift 2 ;;
        --arm64-zip) ARM64_ZIP="$2"; shift 2 ;;
        -h|--help)
            echo "Usage: bash packaging/macos/package-universal-release.sh --version <ver> (--intel-zip <zip> --arm64-zip <zip> | --intel-app <app> --arm64-app <app>)"
            exit 0
            ;;
        *) echo "Unknown argument: $1" >&2; exit 1 ;;
    esac
done

[[ "$(uname -s)" == "Darwin" ]] || { echo "[ERROR] Must run on macOS" >&2; exit 1; }
[[ -n "$VERSION" ]] || { echo "[ERROR] Missing --version" >&2; exit 1; }

CLEAN_VERSION="${VERSION#v}"
CLEAN_VERSION="${CLEAN_VERSION#V}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_ROOT="${SADOU_MAC_UNIVERSAL_BUILD_ROOT:-${SAU_MAC_UNIVERSAL_BUILD_ROOT:-$SCRIPT_DIR/build/universal-package}}"
PAYLOAD_ROOT="$BUILD_ROOT/payload"
PAYLOAD_BASE="$PAYLOAD_ROOT/Library/Application Support/Sadou/universal-installer"
PKG_SCRIPTS="$BUILD_ROOT/pkg-scripts"
PKG_AUDIT_ROOT="$BUILD_ROOT/pkg-audit"
DIST_DIR="${SADOU_MAC_DIST_DIR:-${SAU_MAC_DIST_DIR:-$SCRIPT_DIR/dist/universal}}"
APP_NAME="Sadou"
BUNDLE_ID="com.makergain.sadou"
PACKAGE_ID="com.makergain.sadou.universal"
PKG_OUT="$DIST_DIR/Sadou-mac-$CLEAN_VERSION.pkg"
SIGN_ID="${MAC_INSTALLER_SIGN_IDENTITY:-}"
MAX_DRIVER_MACOS="${SADOU_DRIVER_MAX_MIN_MACOS:-${SAU_DRIVER_MAX_MIN_MACOS:-14.0}}"

TMP_INPUT="$(mktemp -d "${TMPDIR:-/tmp}/sadou-mac-universal.XXXXXX")"
trap 'rm -rf "$TMP_INPUT"' EXIT

if [[ -n "$INTEL_ZIP" || -n "$ARM64_ZIP" ]]; then
    [[ -z "$INTEL_APP" && -z "$ARM64_APP" ]] || { echo "[ERROR] Cannot mix --*-zip and --*-app inputs" >&2; exit 1; }
    [[ -f "$INTEL_ZIP" && -f "$ARM64_ZIP" ]] || { echo "[ERROR] Both --intel-zip and --arm64-zip must exist" >&2; exit 1; }
    # Snapshot inputs so the validated/audited ZIP bytes are identical to the packaged payload.
    cp "$INTEL_ZIP" "$TMP_INPUT/x86_64.zip"
    cp "$ARM64_ZIP" "$TMP_INPUT/arm64.zip"
    INTEL_ZIP="$TMP_INPUT/x86_64.zip"
    ARM64_ZIP="$TMP_INPUT/arm64.zip"
    for arch in x86_64 arm64; do
        python3 "$SCRIPT_DIR/validate_app_archive.py" "$TMP_INPUT/$arch.zip" --app-name "${APP_NAME}.app"
        mkdir -p "$TMP_INPUT/$arch"
        ditto -x -k "$TMP_INPUT/$arch.zip" "$TMP_INPUT/$arch"
    done
    INTEL_APP="$TMP_INPUT/x86_64/$APP_NAME.app"
    ARM64_APP="$TMP_INPUT/arm64/$APP_NAME.app"
fi

[[ -d "$INTEL_APP" && -d "$ARM64_APP" ]] || { echo "[ERROR] Missing Intel or arm64 .app bundle" >&2; exit 1; }

echo "==> [1/4] Auditing Intel (x86_64) & Apple Silicon (arm64) bundles"
AUDIT_EXTRA_ARGS=(
    --expected-version "$CLEAN_VERSION"
    --expected-bundle-id "$BUNDLE_ID"
    --expected-name "$APP_NAME"
    --max-driver-macos "$MAX_DRIVER_MACOS"
)
SKIP_CS="${SADOU_SKIP_CODESIGN_VERIFY:-${SAU_SKIP_CODESIGN_VERIFY:-0}}"
REQ_CS="${SADOU_REQUIRE_CODESIGN:-${SAU_REQUIRE_CODESIGN:-0}}"
if [[ "$SKIP_CS" != "1" && ( -n "$SIGN_ID" || "$REQ_CS" == "1" ) ]]; then
    AUDIT_EXTRA_ARGS+=(--verify-codesign)
fi
python3 "$SCRIPT_DIR/audit_native_app.py" "$INTEL_APP" "x86_64" "${AUDIT_EXTRA_ARGS[@]}"
python3 "$SCRIPT_DIR/audit_native_app.py" "$ARM64_APP" "arm64" "${AUDIT_EXTRA_ARGS[@]}"

echo "==> [2/4] Staging dual-archive payload (zero PackageKit relocation)"
rm -rf "$BUILD_ROOT"
mkdir -p "$PAYLOAD_BASE" "$PKG_SCRIPTS" "$DIST_DIR"
if [[ -n "$INTEL_ZIP" ]]; then
    cp "$INTEL_ZIP" "$PAYLOAD_BASE/x86_64.zip"
    cp "$ARM64_ZIP" "$PAYLOAD_BASE/arm64.zip"
else
    ditto -c -k --sequesterRsrc --keepParent "$INTEL_APP" "$PAYLOAD_BASE/x86_64.zip"
    ditto -c -k --sequesterRsrc --keepParent "$ARM64_APP" "$PAYLOAD_BASE/arm64.zip"
fi

cp "$SCRIPT_DIR/pkg-scripts/universal-preinstall" "$PKG_SCRIPTS/preinstall"
cp "$SCRIPT_DIR/pkg-scripts/universal-postinstall" "$PKG_SCRIPTS/postinstall"
chmod +x "$PKG_SCRIPTS/preinstall" "$PKG_SCRIPTS/postinstall"

echo "==> [3/4] Building universal PKG: $PKG_OUT"
rm -f "$PKG_OUT"
PKGBUILD_ARGS=(
    --root "$PAYLOAD_ROOT"
    --identifier "$PACKAGE_ID"
    --version "$CLEAN_VERSION"
    --install-location "/"
    --scripts "$PKG_SCRIPTS"
)
if [[ -n "$SIGN_ID" ]]; then
    PKGBUILD_ARGS+=(--sign "$SIGN_ID")
fi
pkgbuild "${PKGBUILD_ARGS[@]}" "$PKG_OUT"

# Audit payload has NO raw .app and NO PackageInfo relocation metadata.
LISTING="$BUILD_ROOT/payload-files.txt"
pkgutil --payload-files "$PKG_OUT" > "$LISTING"
grep -Fq "universal-installer/x86_64.zip" "$LISTING"
grep -Fq "universal-installer/arm64.zip" "$LISTING"
if grep -Fq ".app/" "$LISTING"; then
    echo "[ERROR] Raw .app found inside PKG payload!" >&2
    exit 1
fi
rm -rf "$PKG_AUDIT_ROOT"
pkgutil --expand "$PKG_OUT" "$PKG_AUDIT_ROOT"
python3 - "$PKG_AUDIT_ROOT/PackageInfo" <<'PY'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
relocatable = root.attrib.get("relocatable", "").lower() == "true"
direct_bundles = root.findall("bundle")
relocation_children = []
for tag in (
    "bundle-version",
    "upgrade-bundle",
    "update-bundle",
    "atomic-update-bundle",
    "strict-identifier",
    "relocate",
):
    for container in root.findall(tag):
        relocation_children.extend(list(container))
if relocatable or direct_bundles or relocation_children:
    xml_text = ET.tostring(root, encoding="unicode")
    raise SystemExit(f"PackageInfo contains unexpected bundle/relocate metadata:\n{xml_text}")
PY
rm -rf "$PKG_AUDIT_ROOT"

if [[ -n "$SIGN_ID" ]]; then
    python3 "$SCRIPT_DIR/verify_pkg_signature.py" "$PKG_OUT"
fi

# Optional Apple notarization via App Store Connect API Key or Apple ID.
if [[ -n "$SIGN_ID" && -n "${APPLE_API_KEY_PATH:-}" && -n "${APPLE_API_KEY_ID:-}" && -n "${APPLE_API_ISSUER_ID:-}" ]]; then
    echo "==> Notarizing via App Store Connect API Key"
    xcrun notarytool submit "$PKG_OUT" \
        --key "$APPLE_API_KEY_PATH" \
        --key-id "$APPLE_API_KEY_ID" \
        --issuer "$APPLE_API_ISSUER_ID" \
        --timeout 20m --wait
    xcrun stapler staple "$PKG_OUT"
    xcrun stapler validate "$PKG_OUT"
    /usr/sbin/spctl --assess --type install --verbose=4 "$PKG_OUT"
elif [[ -n "$SIGN_ID" && -n "${APPLE_ID:-}" && -n "${APPLE_TEAM_ID:-}" && -n "${APPLE_APP_PASSWORD:-}" ]]; then
    echo "==> Notarizing via Apple ID"
    xcrun notarytool submit "$PKG_OUT" \
        --apple-id "$APPLE_ID" \
        --team-id "$APPLE_TEAM_ID" \
        --password "$APPLE_APP_PASSWORD" \
        --timeout 20m --wait
    xcrun stapler staple "$PKG_OUT"
    xcrun stapler validate "$PKG_OUT"
    /usr/sbin/spctl --assess --type install --verbose=4 "$PKG_OUT"
fi

echo "==> [4/4] Generating SHA-256 & latest-mac.json"
SHA256="$(shasum -a 256 "$PKG_OUT" | awk '{print $1}')"
printf '%s  %s\n' "$SHA256" "$(basename "$PKG_OUT")" > "$DIST_DIR/SHA256SUMS.txt"
python3 - "$DIST_DIR/latest-mac.json" "$CLEAN_VERSION" "$(basename "$PKG_OUT")" "$SHA256" <<'PY'
import json, sys
from pathlib import Path
out, version, filename, sha256 = sys.argv[1:]
Path(out).write_text(
    json.dumps(
        {
            "version": version,
            "platform": "mac",
            "architectures": ["x86_64", "arm64"],
            "minimum_macos": "14.0",
            "package_format": "dual-archive-v2",
            "filename": filename,
            "sha256": sha256,
        },
        indent=2,
    ) + "\n",
    encoding="utf-8",
)
PY
echo "[OK] Universal macOS PKG ready: $PKG_OUT"
