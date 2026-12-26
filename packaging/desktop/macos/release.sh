#!/bin/bash
# Dedicated, ephemeral macOS release runner. Never run on a user's Mac.
set -euo pipefail
[[ $RUNNER_OS == macOS && $GITHUB_ACTIONS == true && $CHEMREFINE_CHANNEL != preview ]]
: "$CHEMREFINE_APPLE_CERTIFICATE" "$CHEMREFINE_APPLE_PASSWORD" "$CHEMREFINE_APPLE_API_KEY"
: "$CHEMREFINE_APPLE_API_ID" "$CHEMREFINE_APPLE_ISSUER"
umask 077
work=$(mktemp -d "$RUNNER_TEMP/publisher.XXXXXXXX")
keychain="$work/signing.keychain-db"
previous=$(security default-keychain -d user | sed 's/^ *"//;s/"$//')
cleanup() {
    security default-keychain -d user -s "$previous" || true
    security delete-keychain "$keychain" || true
    rm -f "$work/cert.p12" "$work/api.p8"
}
trap cleanup EXIT
password=$(openssl rand -hex 30)
security create-keychain -p "$password" "$keychain"
security set-keychain-settings -lut 3000 "$keychain"
security unlock-keychain -p "$password" "$keychain"
security list-keychains -d user -s "$keychain" "$previous"
security default-keychain -d user -s "$keychain"
printf '%s' "$CHEMREFINE_APPLE_CERTIFICATE" | base64 -D > "$work/cert.p12"
printf '%s' "$CHEMREFINE_APPLE_API_KEY" | base64 -D > "$work/api.p8"
security import "$work/cert.p12" -k "$keychain" -P "$CHEMREFINE_APPLE_PASSWORD" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$password" "$keychain" >/dev/null
identity=$(security find-identity -v -p codesigning "$keychain" | awk '/Developer ID Application:/{print $2}')
[[ $identity =~ ^[0-9A-Fa-f]{40}$ ]] || { echo 'Require one Developer ID Application certificate.' >&2; exit 1; }
export CHEMREFINE_MAC_SIGN_IDENTITY="$identity" CHEMREFINE_MAC_NOTARY_PROFILE="ChemRefine-publisher"
xcrun notarytool store-credentials "$CHEMREFINE_MAC_NOTARY_PROFILE" --key "$work/api.p8" \
    --key-id "$CHEMREFINE_APPLE_API_ID" --issuer "$CHEMREFINE_APPLE_ISSUER"
rm -f "$work/cert.p12" "$work/api.p8"
unset CHEMREFINE_APPLE_CERTIFICATE CHEMREFINE_APPLE_PASSWORD CHEMREFINE_APPLE_API_KEY password
bash packaging/desktop/macos/build.sh "$RUNNER_TEMP/app" "$RUNNER_TEMP/installers" "$STEM" "$EDITION" "$VERSION"
