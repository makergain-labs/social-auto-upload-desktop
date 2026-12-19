#!/usr/bin/env bash
# Deep inside-out Mach-O signing for SAU Desktop.app (Hardened Runtime).
# Adapted from Awesome-short-video-maker's macOS release signing flow.

set -euo pipefail

APP_BUNDLE="${1:-}"
IDENTITY="${APPLE_SIGNING_IDENTITY:-${MAC_CODESIGN_IDENTITY:-}}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTITLEMENTS="${ENTITLEMENTS_PATH:-$SCRIPT_DIR/entitlements.plist}"

[[ -n "$APP_BUNDLE" && -d "$APP_BUNDLE" ]] || {
    echo "Usage: bash packaging/macos/sign_app.sh <path/to/SAU Desktop.app>" >&2
    exit 1
}
[[ -n "$IDENTITY" ]] || {
    echo "[ERROR] APPLE_SIGNING_IDENTITY or MAC_CODESIGN_IDENTITY is required" >&2
    exit 1
}
[[ -f "$ENTITLEMENTS" ]] || {
    echo "[ERROR] Missing entitlements plist: $ENTITLEMENTS" >&2
    exit 1
}

echo "==> Signing Mach-O binaries inside-out: $APP_BUNDLE"
tmp_list="$(mktemp)"
trap 'rm -f "$tmp_list"' EXIT

# Collect all regular Mach-O files and sort deepest path first (inside-out signing).
while IFS= read -r -d '' candidate; do
    if LC_ALL=C /usr/bin/file -b "$candidate" 2>/dev/null | grep -q "Mach-O"; then
        depth="$(printf '%s' "$candidate" | tr -cd '/' | wc -c | tr -d ' ')"
        printf '%s\t%s\n' "$depth" "$candidate" >> "$tmp_list"
    fi
done < <(find "$APP_BUNDLE" -type f -print0)

sort -t$'\t' -k1,1nr "$tmp_list" | cut -f2- | while IFS= read -r macho; do
    echo "    codesign: $macho"
    /usr/bin/codesign --force --options runtime --timestamp \
        --entitlements "$ENTITLEMENTS" \
        --sign "$IDENTITY" "$macho"
done

echo "==> Signing outer .app bundle"
/usr/bin/codesign --force --options runtime --timestamp \
    --entitlements "$ENTITLEMENTS" \
    --sign "$IDENTITY" "$APP_BUNDLE"

echo "==> Verifying signature"
/usr/bin/codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"
echo "[OK] Signed and verified: $APP_BUNDLE"
