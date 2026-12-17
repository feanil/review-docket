#!/usr/bin/env python3
"""Rebuild Review Docket's icon files from the SVGs in source/.

Needs only PySide6, which the desktop extra installs. From the top of the checkout:

    uv run --extra desktop python icons/build_icons.py

Writes:
    src/review_docket/static/icons/review-docket.svg         the icon, "Stack" art, any size
    src/review_docket/static/icons/review-docket-<size>.png  the icon, "Bold" art, small sizes
    src/review_docket/static/icons/review-docket-bold.svg    the Bold art, for the web pages' favicon
    src/review_docket/static/icons/review-docket.icns        the icon on a Mac (macOS can't use SVG)
    icons/macos/review-docket.iconset/                       the same, as input for Apple's iconutil

The desktop window, the launcher and the web pages all use the files in static/icons.
On Linux the launcher puts the SVG and the PNGs in the desktop's icon theme; on a Mac it
puts the .icns in the app bundle it makes, and the window shows it in the Dock (see
launcher.py). The iconset is not committed: nothing uses it but iconutil, by hand.

Sizes up to SMALL_MAX get a "Bold" PNG; everything larger is drawn from the
"Stack" SVG. The macOS files use the *-macos.svg sources, which have no drop
shadow, so no pixels sit outside Apple's icon shape (macOS 26 puts icons that
break the shape on a grey backing tile).
"""
from __future__ import annotations

import os
import shutil
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "source"
PACKAGE_ICONS = ROOT.parent / "src" / "review_docket" / "static" / "icons"
NAME = "review-docket"

# Anything shown at this many points (logical pixels) or fewer uses the Bold art.
SMALL_MAX = 48

# Standard icon sizes; those up to SMALL_MAX get a Bold PNG.
PNG_SIZES = tuple(s for s in (16, 22, 24, 32, 48, 64, 96, 128) if s <= SMALL_MAX)

# (iconset file name, icns type, pixel size, point size)
MAC_SLOTS = (
    ("icon_16x16.png", b"icp4", 16, 16),
    ("icon_16x16@2x.png", b"ic11", 32, 16),
    ("icon_32x32.png", b"icp5", 32, 32),
    ("icon_32x32@2x.png", b"ic12", 64, 32),
    ("icon_128x128.png", b"ic07", 128, 128),
    ("icon_128x128@2x.png", b"ic13", 256, 128),
    ("icon_256x256.png", b"ic08", 256, 256),
    ("icon_256x256@2x.png", b"ic14", 512, 256),
    ("icon_512x512.png", b"ic09", 512, 512),
    ("icon_512x512@2x.png", b"ic10", 1024, 512),
)

_renderers: dict[str, QSvgRenderer] = {}


def art(points: int, mac: bool = False) -> Path:
    kind = "bold" if points <= SMALL_MAX else "stack"
    return SRC / f"{NAME}-{kind}{'-macos' if mac else ''}.svg"


def render(svg: Path, px: int) -> QImage:
    r = _renderers.get(str(svg))
    if r is None:
        r = _renderers[str(svg)] = QSvgRenderer(str(svg))
        if not r.isValid():
            sys.exit(f"Could not read {svg}")
    img = QImage(px, px, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    r.render(p)
    p.end()
    return img


def png_bytes(img: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(data)


def save(img: QImage, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes(img))


def write_icns(entries: list[tuple[bytes, bytes]], path: Path) -> None:
    """An .icns file is a header followed by (type, length, PNG data) records."""
    body = b"".join(t + struct.pack(">I", 8 + len(d)) + d for t, d in entries)
    path.write_bytes(b"icns" + struct.pack(">I", 8 + len(body)) + body)


def main() -> None:
    QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    stack_svg = art(SMALL_MAX + 1)

    # The app's icon for QIcon and the icon theme: the SVG, plus a Bold PNG for each small size
    PACKAGE_ICONS.mkdir(parents=True, exist_ok=True)
    for old in PACKAGE_ICONS.glob(f"{NAME}-*.png"):
        old.unlink()
    shutil.copyfile(stack_svg, PACKAGE_ICONS / f"{NAME}.svg")
    shutil.copyfile(art(SMALL_MAX), PACKAGE_ICONS / f"{NAME}-bold.svg")
    for px in PNG_SIZES:
        save(render(art(px), px), PACKAGE_ICONS / f"{NAME}-{px}.png")

    # macOS: an .icns written directly, for the app bundle and the Dock, plus an iconset folder for iconutil
    iconset = ROOT / "macos" / f"{NAME}.iconset"
    shutil.rmtree(iconset, ignore_errors=True)
    entries = []
    for fname, ostype, px, pt in MAC_SLOTS:
        img = render(art(pt, mac=True), px)
        save(img, iconset / fname)
        entries.append((ostype, png_bytes(img)))
    write_icns(entries, PACKAGE_ICONS / f"{NAME}.icns")

    print("Icons written to", PACKAGE_ICONS, "and", iconset)


if __name__ == "__main__":
    main()
