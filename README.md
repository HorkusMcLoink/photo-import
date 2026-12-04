# Photo Import

A small Mac app that copies photos and videos from a memory card into a tidy, geotag-aware
folder structure — and verifies every copy.

1. Plug in your card. It picks the SD card as the source and remembers your destination folder.
2. It finds every photo and video, reads the capture date and GPS position from each file, and
   proposes one folder per day, named after the nearest places to where you shot:

   ```
   2026 10-23 Tacoma, Gig Harbor
   ```

3. You can edit any folder name, check each place on Google Maps, then copy. Files are renamed so the
   date and place come first, and your camera's original name is kept whole:

   ```
   2026 10-23 Tacoma _ADC12345.ARW
   ```

Nothing is ever deleted from the card.

## Features

- Detects the SD card (by bus type / `DCIM` folder) and defaults to it; remembers the last destination.
- One folder per capture date, named `YYYY MM-DD Place, Place` (`UNKNOWN` if nothing is geotagged).
- Place names come from the nearest place within **10 miles** of each GPS point (GeoNames database,
  downloaded once and then used offline). Up to 4 places are listed, then `+more`.
- Preview before anything is copied: editable folder names, per-day checkboxes, example file names,
  and a Google Maps link for every place used in a name.
- Optional file renaming: `<YYYY MM-DD> <Place> <original name>` (place omitted if unknown).
- Every file is copied, then re-read from disk and checked with SHA-256 against the source.
  Re-running skips identical files already there; different files with the same name get `_1`, `_2`…
- Day folders go inside a matching year folder (e.g. `2026`) if one exists in the folder you choose,
  otherwise straight into it (handy for a portable drive while travelling). The app never creates the
  Photos folder or year folders.
- Progress bars for scanning and copying, each with a cancel ✕. Cancelling a copy deletes only the
  files and folders that copy job created.
- Optional "eject card when done" (only if every file verified).
- **Keywords, title & description for stock/SEO (free, on-device):** after each verified copy, writes IPTC + XMP
  metadata: keywords, title, description, city/state/country. JPEGs get it embedded; RAW, HEIC and other
  formats get a `.xmp` sidecar next to the file (Lightroom, Capture One etc. read it). Videos are skipped.
  - From your GPS data: place, region, country and season (seasons are skipped in the tropics). Each day's
    keyword list is editable in the preview before copying.
  - From the image itself: Apple's built-in Vision classifier adds content keywords ("mountain", "sunset"),
    which also feed the generated title and description. Runs on your Mac; nothing is uploaded.
  - Optional time-of-day tags (sunrise, sunset, golden hour, blue hour, night), computed from the capture
    time and location. Off by default because it assumes the camera clock was set to local time.
  - Titles and descriptions are templated ("Mountain near Antigua, Guatemala"); treat all of it as a good
    starting point and review before submitting anywhere. Vision labels are generic, not specific names.

## Requirements

- macOS with Python 3.8+ (`python3` from the Xcode Command Line Tools is fine).
- Optional: Xcode Command Line Tools (`xcode-select --install`) so the app can build its small native
  window on first launch. Without them it opens in your default browser instead.
- Internet on the first scan that has GPS data (one-time ~10 MB place database download).

## Install / build

```bash
git clone https://github.com/<you>/photo-import.git
cd photo-import
./build.sh
```

This creates `dist/Photo Import.app` and `dist/PhotoImport.zip`. Drag the app into Applications.

The app is unsigned, so the first launch is blocked: open **System Settings → Privacy & Security** and
click **Open Anyway** (or run `xattr -cr "/Applications/Photo Import.app"`).

## How it works

- `src/ingest.py` — everything in one standard-library Python file: a tiny local web server (bound to
  `127.0.0.1` with a random per-launch token) serving the UI, plus scanning, naming, copying, verifying.
- `src/PhotoIngestWindow.swift` — a ~150-line native window (WKWebView) around that local page. It is
  compiled once on first launch into `~/Library/Application Support/PhotoIngest/bin/`. If compiling
  isn't possible the app falls back to the browser.
- `src/PhotoImportVision.swift` — a ~40-line command-line helper around Apple's Vision classifier, compiled
  on first launch like the window. Without the Command Line Tools the app still adds location keywords.
- `src/PhotoImport` — the bundle's launcher script. `src/Info.plist`, `src/AppIcon.icns` — bundle files.
- `tools/make_icon.py` — regenerates the icon (needs Pillow).
- Metadata is read with [ExifTool](https://exiftool.org/), downloaded by `build.sh` and bundled.

Files created at runtime (names kept from the app's first name, "PhotoIngest"):

| Path | What |
| --- | --- |
| `~/Library/Application Support/PhotoIngest/config.json` | Last destination folder |
| `~/Library/Application Support/PhotoIngest/cities500.txt` | GeoNames place database |
| `~/Library/Application Support/PhotoIngest/countryInfo.txt`, `admin1CodesASCII.txt` | Country / region names (GeoNames) |
| `~/Library/Logs/PhotoIngest.log` | Log |

## Troubleshooting

- **Opens in the browser instead of its own window** — check the log. A known Command Line Tools bug
  ("redefinition of module 'SwiftBridging'") breaks Swift builds; moving the duplicate file aside fixes it:
  `sudo mv /Library/Developer/CommandLineTools/usr/include/swift/module.modulemap{,.bak}`
- **"The application is not open anymore"** — an old copy is still running: `pkill -f ingest.py`.
- **Place names missing** — the app falls back to larger-city-only online lookups if the place database
  can't be downloaded. Download `cities500.zip` from <https://download.geonames.org/export/dump/>, unzip,
  and put `cities500.txt` in the folder above.

## Credits

- [ExifTool](https://exiftool.org/) by Phil Harvey (Perl Artistic License / GPL).
- Place names: [GeoNames](https://www.geonames.org/), CC BY 4.0.
- Fallback lookups only: OpenStreetMap Nominatim and BigDataCloud reverse geocoding.

## License

MIT — see [LICENSE](LICENSE).
