#!/bin/sh
# Build video-frame-extractor_<version>_all.deb into dist/. Runs in CI (.github/workflows/release.yml);
# needs only dpkg-deb. Pure-Python package on Ubuntu's own PySide6/OpenCV, no bundled venv.
# Usage: packaging/build-deb.sh VERSION
set -eu
VERSION="$1"
PKG=video-frame-extractor
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

PYDIR="$STAGE/usr/lib/python3/dist-packages"
mkdir -p "$PYDIR" "$STAGE/usr/bin" "$STAGE/usr/share/applications" "$STAGE/usr/share/doc/$PKG" "$STAGE/usr/share/$PKG/demo" "$STAGE/DEBIAN"
cp -r "$ROOT/src/video_frame_extractor" "$PYDIR/"
find "$PYDIR" -name __pycache__ -prune -exec rm -rf {} +

cat > "$STAGE/usr/bin/video-frame-extractor" <<'SH'
#!/bin/sh
exec /usr/bin/python3 -m video_frame_extractor "$@"
SH
cat > "$STAGE/usr/bin/frame-extract" <<'SH'
#!/bin/sh
exec /usr/bin/python3 -m video_frame_extractor.cli "$@"
SH
chmod 755 "$STAGE/usr/bin/"*
cp "$ROOT/packaging/video-frame-extractor.desktop" "$STAGE/usr/share/applications/"
# Demo clips (third-party, own licences; see assets/demo/README.md). Found by video_frame_extractor.demo.
cp "$ROOT"/assets/demo/*.mp4 "$ROOT/assets/demo/README.md" "$STAGE/usr/share/$PKG/demo/"
# DEP-5 copyright: the app under LICENSE, the demo clips under their own licences.
{
  cat <<'COPY'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: video-frame-extractor
Source: https://github.com/danielrosehill/Video-Frame-Extractor

Files: *
Copyright: Daniel Rosehill
License: MIT

Files: usr/share/video-frame-extractor/demo/tampere-underpass-16x9.mp4
Copyright: Laura Vaara, soundsofchanges.eu
Comment: "A Walk Through the Rongankatu Underpass, Tampere", trimmed to 15 s and re-encoded.
 Source: https://commons.wikimedia.org/wiki/File:A_Walk_Through_the_Rongankatu_Underpass,_Tampere.webm
License: CC-BY-3.0
 https://creativecommons.org/licenses/by/3.0/

Files: usr/share/video-frame-extractor/demo/munich-cellar-portrait.mp4
Copyright: Pittigrilli
Comment: Trimmed to 15 s and re-encoded.
 Source: https://commons.wikimedia.org/wiki/File:Walk_through_a_seemingly_endless_cellar_below_an_appartment_block_in_Munich,_Germany.webm
License: CC0-1.0
 https://creativecommons.org/publicdomain/zero/1.0/

License: MIT
COPY
  sed 's/^$/./; s/^/ /' "$ROOT/LICENSE"
} > "$STAGE/usr/share/doc/$PKG/copyright"

SIZE=$(du -sk "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" <<CTRL
Package: $PKG
Version: $VERSION
Architecture: all
Maintainer: Daniel Rosehill <public@danielrosehill.com>
Installed-Size: $SIZE
Depends: python3 (>= 3.12), python3-pyside6.qtcore, python3-pyside6.qtgui, python3-pyside6.qtwidgets, python3-pyside6.qtmultimedia, python3-opencv, python3-numpy, python3-pil, fonts-dejavu-core, ffmpeg
Section: video
Priority: optional
Homepage: https://github.com/danielrosehill/Video-Frame-Extractor
Description: Scrub a video frame by frame, magnify, crop and save frames
 Desktop app to step through a video frame-accurately, zoom and magnify,
 crop to free, clip or standard aspect ratios, and save single frames or
 batches (every Nth frame, every N seconds, evenly spaced, random) with a
 manifest.json of SHA-256 hashes. Includes the frame-extract CLI.
CTRL

mkdir -p "$ROOT/dist"
dpkg-deb --root-owner-group --build "$STAGE" "$ROOT/dist/${PKG}_${VERSION}_all.deb"
