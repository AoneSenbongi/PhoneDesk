#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

root=$(cd -- "$(dirname -- "$0")/.." && pwd)
sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:-}}
if [[ -z "$sdk" ]]; then
    printf '%s\n' 'ANDROID_SDK_ROOT または ANDROID_HOME を設定してください。' >&2
    exit 1
fi

platform="$sdk/platforms/android-36/android.jar"
tools="$sdk/build-tools/36.0.0"
output="$root/build/phone-view-linux"
classes="$output/classes"
dex="$output/dex"
mkdir -p "$classes" "$dex"

javac -source 8 -target 8 -bootclasspath "$platform" -d "$classes" \
    "$root/phone-view/src/com/phonedesk/view/MainActivity.java"
mapfile -d '' class_files < <(find "$classes" -name '*.class' -print0)
"$tools/d8" --lib "$platform" --min-api 26 --output "$dex" "${class_files[@]}"
"$tools/aapt2" link -o "$output/unsigned.apk" -I "$platform" \
    --manifest "$root/phone-view/AndroidManifest.xml" --min-sdk-version 26 --target-sdk-version 36
zip -q -j "$output/unsigned.apk" "$dex/classes.dex"
"$tools/zipalign" -f 4 "$output/unsigned.apk" "$output/aligned.apk"

keystore=${PHONEDESK_VIEW_KEYSTORE:-"${XDG_DATA_HOME:-$HOME/.local/share}/PhoneDesk/view-debug.keystore"}
if [[ ! -f "$keystore" ]]; then
    mkdir -p "$(dirname -- "$keystore")"
    keytool -genkeypair -keystore "$keystore" -alias androiddebugkey -storepass android \
        -keypass android -dname "CN=Android Debug" -keyalg RSA -keysize 2048 -validity 10000
fi
"$tools/apksigner" sign --ks "$keystore" --ks-key-alias androiddebugkey --ks-pass pass:android \
    --key-pass pass:android --out "$output/phone-desk-view.apk" "$output/aligned.apk"
"$tools/apksigner" verify "$output/phone-desk-view.apk"
printf '%s\n' "$output/phone-desk-view.apk"
