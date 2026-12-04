#!/bin/bash
# Builds dist/"Photo Import.app" and dist/PhotoImport.zip.
# Needs curl and tar (both ship with macOS). ExifTool is downloaded at build time.
set -euo pipefail
cd "$(dirname "$0")"
EXIFTOOL_VERSION="13.64"

APP="dist/Photo Import.app"
rm -rf dist
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/exiftool"
cp src/Info.plist "$APP/Contents/Info.plist"
cp src/PhotoImport "$APP/Contents/MacOS/PhotoImport"
chmod +x "$APP/Contents/MacOS/PhotoImport"
cp src/ingest.py src/PhotoIngestWindow.swift src/PhotoImportVision.swift src/AppIcon.icns "$APP/Contents/Resources/"

echo "Fetching ExifTool $EXIFTOOL_VERSION ..."
TMP="$(mktemp -d)"
curl -fsSL "https://codeload.github.com/exiftool/exiftool/tar.gz/refs/tags/$EXIFTOOL_VERSION" | tar xz -C "$TMP"
SRC="$(echo "$TMP"/exiftool-*)"
cp "$SRC/exiftool" "$SRC/LICENSE" "$APP/Contents/Resources/exiftool/"
cp -R "$SRC/lib" "$APP/Contents/Resources/exiftool/lib"
chmod +x "$APP/Contents/Resources/exiftool/exiftool" "$APP/Contents/Resources/ingest.py"
rm -rf "$TMP"

(cd dist && zip -qr -X PhotoImport.zip "Photo Import.app")
echo "Done: dist/Photo Import.app  and  dist/PhotoImport.zip"
