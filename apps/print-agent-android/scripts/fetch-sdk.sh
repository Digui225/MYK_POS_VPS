#!/usr/bin/env bash
# Récupère la bibliothèque d'impression du fabricant (libPosApi-C.so, SDK Ciontek « vpos »)
# dans l'appli de démonstration installée d'usine sur le terminal branché en USB (adb).
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
apk=$(adb shell pm path com.a26c.demo | head -1 | sed 's/^package://' | tr -d '\r')
[ -n "$apk" ] || { echo "Appli de démonstration Ciontek (com.a26c.demo) introuvable sur le terminal" >&2; exit 1; }
adb pull "$apk" "$tmp/demo.apk" >/dev/null
mkdir -p app/src/main/jniLibs/armeabi-v7a
unzip -o -j -q "$tmp/demo.apk" "lib/armeabi-v7a/libPosApi-C.so" -d app/src/main/jniLibs/armeabi-v7a
sha256sum app/src/main/jniLibs/armeabi-v7a/libPosApi-C.so
