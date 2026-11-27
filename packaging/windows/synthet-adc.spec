# PyInstaller spec for the Windows build. Run from the repo root:
#
#     pyinstaller --noconfirm packaging/windows/synthet-adc.spec
#
# Output: dist/synthet-adc/ (a folder with synthet-adc.exe and its libraries).
# It is a folder build rather than a single exe on purpose: it starts faster,
# trips fewer antivirus heuristics, and leaves the Qt DLLs replaceable (LGPL).
import os

from PyInstaller.utils.hooks import collect_data_files

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))

a = Analysis(
    [os.path.join(SPECPATH, "launcher.py")],
    pathex=[os.path.join(ROOT, "src")],
    # The PortAudio and libsndfile DLLs ship inside these two data packages.
    datas=collect_data_files("_sounddevice_data") + collect_data_files("_soundfile_data"),
    # mido picks its backend by name at run time, so nothing imports these.
    hiddenimports=["mido.backends.rtmidi", "rtmidi"],
    # pedalboard (the optional FX chain) is GPLv3; bundling it would put the
    # whole download under the GPL. Leave it out even if it is installed.
    excludes=["pedalboard", "tkinter"],
)

# The app is plain Qt Widgets. PyInstaller's Qt hook also pulls in the QML,
# Quick, PDF and virtual-keyboard libraries (through plugins the app never
# loads) and a 20 MB software OpenGL fallback; dropping them saves ~50 MB.
UNUSED = ("opengl32sw", "qt6pdf", "qt6quick", "qt6qml", "qt6virtualkeyboard",
          "qt6opengl", "qtvirtualkeyboard", "qpdf")


def _wanted(entry):
    name = os.path.basename(entry[0]).lower()
    return not name.startswith(UNUSED)


a.binaries = [b for b in a.binaries if _wanted(b)]
a.datas = [d for d in a.datas if "translations" not in d[0].replace("\\", "/").split("/")]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name="synthet-adc",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="synthet-adc", upx=False)
