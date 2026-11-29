# about.py
"""The About box: version, licence, links, and the third-party licence texts.

Opened from the Settings panel. The wording lives in ABOUT_TEXT below so it is
easy to rewrite.
"""
import os
import platform
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from . import __version__
from . import branding
from .appearance import INSTRUMENT_STYLE, MINT

REPO_URL = "https://github.com/Solteris-Dev/synthet-adc"
AUTHOR_URL = "https://github.com/Solteris-Dev"

# Shown under the name and version. Rich text; keep it short.
ABOUT_TEXT = (
    "Thank you for trying this experimental software! I hope you have fun with it.<br><br>"
    "It's designed to feel like a computer-native instrument. "
    f'-<a style="color:{MINT}" href="{AUTHOR_URL}">Solteris-Dev</a><br>'
    "Licensed under the Apache License 2.0. Provided as-is, with no warranty.<br>"
    f'Source code and issue tracker: <a style="color:{MINT}" href="{REPO_URL}">{REPO_URL}</a>'
)

THIRD_PARTY_BUNDLED = (
    "This download includes Qt for Python (PySide6), NumPy, PortAudio, "
    "libsndfile, mido and RtMidi, each under its own licence."
)
THIRD_PARTY_SOURCE = (
    "synthet-adc runs on Qt for Python (PySide6), NumPy, sounddevice "
    "(PortAudio) and soundfile (libsndfile), each under its own licence."
)


def licenses_dir():
    """The folder of third-party licence texts that ships inside the Windows
    download, or None when running from source (where there is no such folder)."""
    root = getattr(sys, "_MEIPASS", None)
    path = os.path.join(root, "licenses") if root else None
    return path if path and os.path.isdir(path) else None


class AboutDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("About synthet-adc")
        self.setMinimumWidth(420)
        self.setStyleSheet(INSTRUMENT_STYLE)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setSpacing(10)

        self.logo = None
        path = branding.logo_path()
        if path:
            self.logo = QtWidgets.QLabel()
            self.logo.setPixmap(QtGui.QPixmap(path))     # the artwork, whole and unscaled
            lay.addWidget(self.logo)

        title = QtWidgets.QLabel(f"<b>synthet-adc</b> {__version__}")
        title.setStyleSheet("font-size:16pt;")
        lay.addWidget(title)

        body = QtWidgets.QLabel(ABOUT_TEXT)
        body.setWordWrap(True)
        body.setOpenExternalLinks(True)
        body.setTextInteractionFlags(QtCore.Qt.TextBrowserInteraction)
        lay.addWidget(body)

        folder = licenses_dir()
        third = QtWidgets.QLabel(THIRD_PARTY_BUNDLED if folder else THIRD_PARTY_SOURCE)
        third.setWordWrap(True)
        lay.addWidget(third)

        # Handy to copy into a bug report.
        self.versions = QtWidgets.QLabel(
            f"Python {platform.python_version()} · Qt {QtCore.qVersion()} · "
            f"{platform.system()} {platform.release()}")
        self.versions.setProperty("quiet", True)
        self.versions.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        lay.addWidget(self.versions)

        btns = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        self.btnLicenses = None
        if folder:
            self.btnLicenses = btns.addButton(
                "Third-party licences", QtWidgets.QDialogButtonBox.ActionRole)
            self.btnLicenses.setToolTip("Open the folder with the licence texts")
            self.btnLicenses.clicked.connect(
                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder)))
        about_qt = btns.addButton("About Qt", QtWidgets.QDialogButtonBox.ActionRole)
        about_qt.clicked.connect(QtWidgets.QApplication.aboutQt)
        btns.rejected.connect(self.accept)
        btns.accepted.connect(self.accept)
        # Any spare height goes here, above the buttons. Without this it is
        # shared out between the labels and the text ends up unevenly spaced.
        lay.addStretch(1)
        lay.addWidget(btns)
