#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname -m)" == "arm64" ]] || { echo "此脚本需要 Apple Silicon Mac" >&2; exit 1; }
ROOT="$PWD"
CACHE="$ROOT/.runtime/macbuild"
mkdir -p "$CACHE" dist
WORK="$(mktemp -d "$CACHE/build.XXXXXXXX")"
APP="$WORK/GPTBot.app"
RES="$APP/Contents/Resources"
mkdir -p "$RES" "$APP/Contents/MacOS"
npm --prefix frontend run build
./macos/package-service.sh "$RES/Service"
"${PYTHON:-python}" macos/speech.py "$RES/Service/speech"
cp docs/GPTBot-Meetings.pdf "$RES/"
cp macos/Info.plist "$APP/Contents/Info.plist"
if [[ ! -f "$CACHE/GPTBot.icns" || macos/icon.swift -nt "$CACHE/GPTBot.icns" || macos/GPTBot.png -nt "$CACHE/GPTBot.icns" ]]; then
  mkdir -p "$CACHE/GPTBot.iconset"
  swiftc -module-cache-path "$CACHE/clang" macos/icon.swift -o "$CACHE/MakeIcon"
  "$CACHE/MakeIcon" macos/GPTBot.png "$CACHE/GPTBot.iconset"
  iconutil --convert icns "$CACHE/GPTBot.iconset" -o "$CACHE/GPTBot.icns"
fi
cp "$CACHE/GPTBot.icns" "$RES/"
swiftc -target arm64-apple-macos14.0 -module-cache-path "$CACHE/clang" \
 -framework Cocoa -framework WebKit -framework ScreenCaptureKit -framework ApplicationServices -framework Vision \
 -O macos/ScreenWindow.swift macos/ScreenChannel.swift macos/ScreenPicker.swift macos/MeetingImport.swift macos/main.swift -o "$APP/Contents/MacOS/GPTBot"
plutil -lint "$APP/Contents/Info.plist"
codesign -f --sign - --timestamp=none "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
ditto -c -k --keepParent --sequesterRsrc "$APP" "$WORK/GPTBot-macOS-arm64.zip"
for output in 'GPTBot.app' 'GPTBot-macOS-arm64.zip'; do
  if [[ -e "dist/$output" ]]; then mv "dist/$output" "$WORK/previous-$output"; fi
  mv "$WORK/$output" "dist/$output"
done
(cd dist && shasum -a 256 GPTBot-macOS-arm64.zip > SHA256SUMS)
echo "已生成 $ROOT/dist/GPTBot.app 和 $ROOT/dist/GPTBot-macOS-arm64.zip"
