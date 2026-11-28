# branding.py
"""The logo: where it is, and the icons made from it.

The artwork lives in `icons-and-assets/` at the top of the repository and is
used as it is. It is wider than it is tall, so an icon (which must be square)
takes the square in the middle of it, where the cursor and the note are. The
About box shows the whole picture.

The Windows build bundles the picture and makes the exe's and the installer's
`.ico` from it at build time (see packaging/windows/synthet-adc.spec), so
replacing the PNG is all it takes to change every icon.
"""
import os
import struct
import sys

from PySide6 import QtCore, QtGui

LOGO_DIR = "icons-and-assets"
LOGO_FILE = "synthet-adc.png"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def logo_path():
    """The logo file, or None if it is not there (an install from a wheel
    has no copy of it; the app then simply has no icon)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for base in (getattr(sys, "_MEIPASS", None), os.path.join(here, "..", "..")):
        if base:
            path = os.path.normpath(os.path.join(base, LOGO_DIR, LOGO_FILE))
            if os.path.isfile(path):
                return path
    return None


def icon_image(size, path=None):
    """The middle square of the logo, `size` pixels a side, or None."""
    path = path or logo_path()
    image = QtGui.QImage(path) if path else QtGui.QImage()
    if image.isNull():
        return None
    side = min(image.width(), image.height())
    square = image.copy((image.width() - side) // 2, (image.height() - side) // 2,
                        side, side)
    # Pixel art: keep hard edges when enlarging by a whole number, smooth otherwise.
    crisp = size >= side and size % side == 0
    return square.scaled(size, size, QtCore.Qt.IgnoreAspectRatio,
                         QtCore.Qt.FastTransformation if crisp
                         else QtCore.Qt.SmoothTransformation)


def app_icon(path=None):
    """The window icon, in every size the system may ask for. Empty when
    there is no logo."""
    icon = QtGui.QIcon()
    for size in ICON_SIZES:
        image = icon_image(size, path)
        if image is not None:
            icon.addPixmap(QtGui.QPixmap.fromImage(image))
    return icon


def write_ico(dest, path=None, sizes=ICON_SIZES):
    """Write a Windows `.ico` holding the icon at each of `sizes`. Returns
    False (and writes nothing) when there is no logo. Needs no QApplication."""
    blobs = []
    for size in sizes:
        image = icon_image(size, path)
        if image is None:
            return False
        buffer = QtCore.QBuffer()
        buffer.open(QtCore.QIODevice.WriteOnly)
        if not image.save(buffer, "ICO"):
            raise RuntimeError(f"could not encode the {size} px icon")
        one = bytes(buffer.data())
        # A one-picture .ico: 6-byte header, one 16-byte entry, then the data.
        entry = one[6:22]
        length, offset = struct.unpack("<II", entry[8:16])
        blobs.append((entry[:8], one[offset:offset + length]))
    head = struct.pack("<HHH", 0, 1, len(blobs))
    at = len(head) + 16 * len(blobs)
    entries, data = b"", b""
    for first8, blob in blobs:
        entries += first8 + struct.pack("<II", len(blob), at + len(data))
        data += blob
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(head + entries + data)
    return True
