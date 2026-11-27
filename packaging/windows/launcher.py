"""Entry point of the frozen Windows build (see synthet-adc.spec).

The exe is built without a console, so an exception at startup would close the
app with nothing on screen. This wrapper shows it in a message box instead.

    synthet-adc.exe                      start the app
    synthet-adc.exe --self-test OUT.txt  check the bundle, write a report, exit

The self-test is what the build workflow runs against the finished exe: it
loads the bundled PortAudio and libsndfile DLLs and builds the main window
off-screen with a stub audio stream, so it passes on a machine with no sound
card. Exit code 0 means every check passed.
"""
import os
import sys
import traceback


def _self_test(report_path):
    lines = []
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            lines.append(f"[OK]   {name}: {fn()}")
        except Exception:
            ok = False
            lines.append(f"[FAIL] {name}\n{traceback.format_exc()}")

    os.environ["QT_QPA_PLATFORM"] = "offscreen"

    def portaudio():
        import sounddevice as sd
        return sd.get_portaudio_version()[1]

    def libsndfile():
        import tempfile
        import numpy as np
        import soundfile as sf
        path = os.path.join(tempfile.mkdtemp(), "t.wav")
        sf.write(path, np.zeros((64, 2), dtype="float32"), 48000)
        return f"{sf.__libsndfile_version__}, wrote {os.path.getsize(path)} bytes"

    def midi():
        from synthet import midi_io
        if not midi_io._HAVE_MIDI:
            raise RuntimeError("mido is not in the bundle")
        return f"backend loaded, inputs: {midi_io.mido.get_input_names()}"

    def window():
        import sounddevice as sd

        class StubStream:
            def __init__(self, *a, **k): pass
            def start(self): pass
            def stop(self): pass
            def close(self): pass

        sd.OutputStream = StubStream
        from PySide6 import QtWidgets
        from synthet import app as app_module
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = app_module.Main()
        win.show()
        for _ in range(5):
            qapp.processEvents()
        for name in ("bitstring", "modulokoto", "strings"):
            if not win.engine.set_synth(name):
                raise RuntimeError(f"voice bank {name} did not load")
        folder = app_module.recordings_dir()
        win.close()
        return f"main window built, recordings go to {folder}"

    def version():
        import synthet
        return synthet.__version__

    check("version", version)
    check("portaudio", portaudio)
    check("libsndfile", libsndfile)
    check("midi", midi)
    check("window", window)

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


def _show_error(text):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "synthet-adc could not start", 0x10)
    except Exception:
        pass


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--self-test":
        return _self_test(sys.argv[2])
    try:
        from synthet.app import main as app_main
        return app_main()
    except Exception as exc:
        hint = ""
        if "PortAudio" in type(exc).__name__ or "PortAudio" in str(exc):
            hint = ("No usable audio output device was found. Connect or enable "
                    "speakers/headphones in Windows sound settings, then start "
                    "synthet-adc again.\n\n")
        _show_error(hint + traceback.format_exc()[-1500:])
        return 1


if __name__ == "__main__":
    sys.exit(main())
