# PyInstaller spec for the Windows build. Run from the repo root:
#
#     pyinstaller --noconfirm packaging/windows/synthet-adc.spec
#
# Output: dist/synthet-adc/ (a folder with synthet-adc.exe and its libraries).
# It is a folder build rather than a single exe on purpose: it starts faster,
# trips fewer antivirus heuristics, and leaves the Qt DLLs replaceable (LGPL).
import os
import sys
from importlib import metadata

from PyInstaller.utils.hooks import collect_data_files

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
VENDORED = os.path.join(ROOT, "packaging", "licenses")

# The exe's icon (and the installer's, which reads the same file) is made
# here from the logo in icons-and-assets/, so there is one picture to change.
sys.path.insert(0, os.path.join(ROOT, "src"))
from synthet import branding  # noqa: E402

LOGO = os.path.join(ROOT, branding.LOGO_DIR, branding.LOGO_FILE)
ICON = os.path.join(ROOT, "build", "synthet-adc.ico")
if not branding.write_ico(ICON, LOGO):
    raise SystemExit(f"logo not found: {LOGO}")


a = Analysis(
    [os.path.join(SPECPATH, "launcher.py")],
    pathex=[os.path.join(ROOT, "src")],
    # The PortAudio and libsndfile DLLs ship inside these two data packages.
    datas=(collect_data_files("_sounddevice_data") + collect_data_files("_soundfile_data")
           + [(LOGO, branding.LOGO_DIR)]),     # the window icon and the About box
    # mido picks its backend by name at run time, so nothing imports these.
    hiddenimports=["mido.backends.rtmidi", "rtmidi"],
    # pedalboard is GPLv3; bundling it would put the whole download under
    # the GPL. The app no longer uses it at all; this keeps it out even if
    # it is installed on the machine that builds.
    # setuptools is build tooling that a hook drags in; the app never uses it.
    excludes=["pedalboard", "tkinter", "setuptools", "pkg_resources"],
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


# Keep only the plain 64-bit PortAudio DLL. The sounddevice wheel (and the
# PyInstaller hook for it) also brings 32-bit, ARM and macOS builds, and
# `*-asio.dll` builds that include Steinberg's ASIO SDK (GPLv3 or a
# proprietary licence). sounddevice loads an ASIO build only when
# SD_ENABLE_ASIO is set, so leaving them out changes nothing at run time and
# keeps the download free of ASIO's terms. The exe's self-test checks this.
def _portaudio_ok(entry):
    dest = entry[0].replace("\\", "/")
    if "portaudio-binaries/" not in dest:
        return True
    return os.path.basename(dest) == "libportaudio64bit.dll"


a.binaries = [b for b in a.binaries if _portaudio_ok(b)]
a.datas = [d for d in a.datas if _portaudio_ok(d)]
_kept = [e[0] for e in list(a.binaries) + list(a.datas) if "portaudio-binaries" in e[0]]
if len(_kept) != 1:
    raise SystemExit(f"expected exactly one PortAudio DLL in the bundle, got {_kept}")


# --- third-party licence texts ------------------------------------------------
# Everything below fills dist/synthet-adc/_internal/licenses/, which the About
# dialog opens. The list of packages is worked out from what was actually
# bundled, and each package's licence files are copied from its installed
# metadata, so the folder stays right when dependency versions change.
def _bundled_distributions():
    tops = {entry[0].split(".")[0] for entry in a.pure}
    for dest, _src, _kind in list(a.binaries) + list(a.datas):
        tops.add(dest.replace("\\", "/").split("/")[0].split(".")[0])
    owners = metadata.packages_distributions()
    candidates = {dist for top in tops for dist in owners.get(top, [])}
    candidates.discard("synthet-adc")
    # Several distributions can share one top-level package (PySide6 is split
    # into Essentials, Addons, ..., and they all list PySide6/__init__.py).
    # Keep a distribution only if a file that is its alone is in the bundle.
    bundled = {os.path.normcase(os.path.abspath(e[1]))
               for e in list(a.pure) + list(a.binaries) + list(a.datas)}
    owned = {}
    for name in candidates:
        dist = metadata.distribution(name)
        owned[name] = {os.path.normcase(os.path.abspath(str(dist.locate_file(f))))
                       for f in dist.files or []}
    names = set()
    for name, files in owned.items():
        shared = set().union(*(other for n, other in owned.items() if n != name))
        if (files - shared) & bundled:
            names.add(name)
    names.add("pyinstaller")            # its bootloader is the exe itself
    return sorted(names, key=str.lower)


def _licence_name(meta):
    """Best short description of a package's licence from its metadata."""
    expr = meta.get("License-Expression")
    if expr:
        return expr
    field = (meta.get("License") or "").strip().splitlines()[0:1]
    field = field[0] if field and len(field[0]) <= 200 else ""
    classifiers = ", ".join(c.split(" :: ")[-1] for c in meta.get_all("Classifier") or []
                            if c.startswith("License"))
    if field and classifiers:
        return f"{field} ({classifiers})"
    return field or classifiers or "see its licence file"


def _source_url(meta):
    urls = {}
    for entry in meta.get_all("Project-URL") or []:
        label, _, url = entry.partition(",")
        urls[label.strip().lower()] = url.strip()
    for label in ("source", "source code", "repository", "homepage", "home"):
        if label in urls:
            return urls[label]
    return meta.get("Home-page") or next(iter(urls.values()), "")


def _licence_files(dist):
    """(source path, path inside the package's licence folder) pairs."""
    out = []
    for f in dist.files or []:
        parts = f.parts
        name = f.name.upper()
        named = any(k in name for k in ("LICEN", "COPYING", "NOTICE", "AUTHORS"))
        in_info = parts[0].endswith(".dist-info")
        if name.startswith("LICENSEREF-QT-COMMERCIAL"):
            continue                    # the commercial Qt terms do not apply here
        if in_info and (named or "licenses" in parts[1:-1]):
            rel = parts[2:] if len(parts) > 2 and parts[1] == "licenses" else parts[1:]
        elif named or parts[0] == "licensing":
            rel = parts
        else:
            continue
        src = str(dist.locate_file(f))
        if os.path.isfile(src):
            out.append((src, "/".join(rel)))
    return out


def _add(src, dest):
    if not os.path.isfile(src):
        raise SystemExit(f"licence file missing: {src}")
    a.datas.append((dest.replace("/", os.sep), src, "DATA"))


rows = []
for dist_name in _bundled_distributions():
    dist = metadata.distribution(dist_name)
    meta = dist.metadata
    folder = f"{meta['Name']}-{dist.version}"
    files = _licence_files(dist)
    for src, rel in files:
        _add(src, f"licenses/{folder}/{rel}")
    if files:
        texts = folder
    elif meta["Name"].lower().startswith(("pyside6", "shiboken6")):
        texts = "Qt-and-PySide6"
    else:
        texts = "(no licence file in the package)"
    rows.append((meta["Name"], dist.version, _licence_name(meta), _source_url(meta), texts))

py_licence = os.path.join(sys.base_prefix, "LICENSE.txt")
_add(py_licence, "licenses/Python/LICENSE.txt")
_add(os.path.join(ROOT, "LICENSE"), "licenses/synthet-adc/LICENSE")
_add(os.path.join(VENDORED, "LGPL-3.0.txt"), "licenses/Qt-and-PySide6/LGPL-3.0.txt")
_add(os.path.join(VENDORED, "GPL-3.0.txt"), "licenses/Qt-and-PySide6/GPL-3.0.txt")
_add(os.path.join(VENDORED, "PortAudio-LICENSE.txt"), "licenses/PortAudio/LICENSE.txt")

pyside_version = metadata.version("PySide6")
table = "\n".join(
    f"  {name} {version}\n      licence: {licence}\n      texts:   {folder}\n      source:  {url}"
    for name, version, licence, url, folder in rows)
summary = f"""Third-party software in this build of synthet-adc
==================================================

synthet-adc itself is licensed under the Apache License 2.0
(synthet-adc/LICENSE). This download also contains the software below. Each
keeps its own licence; the texts are in the folders next to this file.

Python packages
---------------
{table}

Also in this folder
-------------------
  Python {sys.version.split()[0]} runtime
      licence: Python Software Foundation License
      texts:   Python/LICENSE.txt (it also lists the libraries Python itself
               ships with, such as OpenSSL, libffi, bzip2, xz, zstd and expat)

  Qt libraries (shipped with PySide6 {pyside_version})
      licence: GNU Lesser General Public License 3.0
      texts:   Qt-and-PySide6/LGPL-3.0.txt and GPL-3.0.txt (the LGPL is
               written as an addition to the GPL, so both are included)
      source:  https://download.qt.io/

  PortAudio (inside sounddevice)
      licence: MIT-style
      texts:   PortAudio/LICENSE.txt
      note:    only the build without ASIO support is included

  libsndfile and its codecs (inside soundfile)
      licence: LGPL 2.1 or later, and BSD
      texts:   the soundfile folder above

  Microsoft Visual C++ runtime (VCRUNTIME140*.dll)
      redistributed under Microsoft's terms for the Visual C++ runtime

About the LGPL libraries
------------------------
Qt, PySide6, shiboken6 and libsndfile are used under the GNU Lesser General
Public License. They are separate files in this folder (DLL and .pyd files),
not merged into synthet-adc.exe, so you can replace them with your own builds
of the same libraries.

This list is generated when the download is built. It is a good-faith summary,
not legal advice.
"""
os.makedirs(workpath, exist_ok=True)
summary_path = os.path.join(workpath, "third-party-README.txt")
with open(summary_path, "w", encoding="utf-8") as f:
    f.write(summary)
_add(summary_path, "licenses/README.txt")

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name="synthet-adc",
    console=False,
    upx=False,
    icon=ICON,
)
coll = COLLECT(exe, a.binaries, a.datas, name="synthet-adc", upx=False)
