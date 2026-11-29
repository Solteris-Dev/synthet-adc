"""Entry point of the frozen Windows build (see synthet-adc.spec).

The exe is built without a console, so an exception at startup would close the
app with nothing on screen. This wrapper shows it in a message box instead.

    synthet-adc.exe                      start the app
    synthet-adc.exe --self-test OUT.txt  check the bundle, write a report, exit

The self-test is what the build workflow runs against the finished exe: it
loads the bundled PortAudio and libsndfile DLLs, builds the main window
off-screen with a stand-in audio stream and plays a strum on every voice bank
through the engine, so it passes on a machine with no sound card. One check,
"sound", does open the real stream (silently) to report which sound system
and latency the built app gets; having no sound card is not a failure there.
Exit code 0 means every check passed.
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
        if "SD_ENABLE_ASIO" in os.environ:
            raise RuntimeError("SD_ENABLE_ASIO is still set (see main)")
        import sounddevice as sd
        return sd.get_portaudio_version()[1]

    def sound():
        # The stream the app itself would get, opened for real (the window
        # check below uses a stand-in): which sound system, and how late.
        # A machine with no sound card, like the one that builds this, has
        # none, and that is not a failure. Nothing is played.
        from synthet.audio_engine import AudioEngine
        engine = AudioEngine(low_latency=True)
        try:
            engine.set_master(0)
            if engine.stream is None:
                return f"no output here ({engine.audio_error})"
            delay = engine.latency
            said = (engine.audio_system or "default stream") + (
                f" on {engine.audio_device}" if engine.audio_device else "") + (
                f", latency {delay * 1000:.0f} ms" if delay else ", latency not reported")
            if engine.low_latency_refused:
                said += f"; low-latency output refused: {engine.low_latency_refused}"
            # An open stream is not yet a working one: the sound card has to
            # come and ask for audio. (Only a real stream says it is running;
            # a stand-in, as in the tests, is not asked.)
            if getattr(engine.stream, "active", False):
                import time
                waited = 0.0
                while engine.blocks == 0 and waited < 2.0:
                    time.sleep(0.05)
                    waited += 0.05
                if engine.blocks == 0:
                    raise RuntimeError(
                        f"{said}: the stream is running but the sound card never asked for audio")
                said += f", the sound card is asking for audio (first block after {waited * 1000:.0f} ms)"
            return said
        finally:
            engine.close()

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

    def midi_file():
        # "Play a file" in Settings, Help plays a MIDI file: the reader has
        # to be in the bundle too, not only the part that opens a port.
        import tempfile
        import mido
        from synthet import demo
        song = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        song.tracks.append(track)
        for note in (60, 64, 67):
            track.append(mido.Message("note_on", note=note, velocity=90, time=0))
            track.append(mido.Message("note_off", note=note, velocity=0, time=240))
        path = os.path.join(tempfile.mkdtemp(prefix="synthet-selftest-"), "three.mid")
        song.save(path)
        made = demo.load(path)
        notes = [step[1] for step in made["steps"] if step[0] == "note"]
        if notes != [60, 64, 67]:
            raise RuntimeError(f"a MIDI file of three notes was read as {notes}")
        return f"a MIDI file of {len(notes)} notes was written, read and made into a demo"

    def window():
        # The engine's own handle on sounddevice (a stand-in where there is
        # no PortAudio; the "portaudio" check is the one that tests the DLL).
        from synthet.audio_engine import sd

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
        try:
            win.show()
            for _ in range(5):
                qapp.processEvents()
            # What a newcomer does first (a slow sweep of the mouse, a click
            # on a string, a key), played through the window's own handlers
            # at the volume it opens with: each has to pluck, and to come
            # out above its floor. Before anything below changes a setting.
            from synthet import firstsound
            first = firstsound.measure(win)
            wrong = firstsound.problems(first)
            if wrong:
                raise RuntimeError("a newcomer's first moves: " + "; ".join(wrong))
            # Every voice bank has to make sound, not just be built: a strum is
            # played through the engine's own block routine, which raises here if
            # a bank cannot render (on the sound card's thread it would not).
            import numpy as np
            out = np.zeros((256, 2), dtype="float32")
            win.engine.set_master(100)
            # Reverb off for this: with it on, a bank that made no sound would be
            # credited with the tail of the bank played before it.
            win.engine.set_reverb_enabled(False)
            heard = []
            for name in ("bitstring", "modulokoto", "strings"):
                if not win.engine.set_synth(name):
                    raise RuntimeError(f"voice bank {name} did not load")
                for string in range(6):
                    win.engine.pluck(string, 1.0)
                peak = 0.0
                for _ in range(40):
                    win.engine._callback(out, 256, None, None)
                    if not np.all(np.isfinite(out)):
                        raise RuntimeError(f"voice bank {name} produced something that is not sound")
                    peak = max(peak, float(np.max(np.abs(out))))
                if not isinstance(win.engine.synth, win.engine.SYNTHS[name]):
                    raise RuntimeError(f"voice bank {name} was not the one playing")
                if peak <= 0.0:
                    raise RuntimeError(f"voice bank {name} made no sound")
                heard.append(f"{name} {peak:.2f}")
            win.engine.set_reverb_enabled(True)
            folder = app_module.recordings_dir()
            if win.prefs is not None:
                raise RuntimeError("the self-test must not touch saved settings")
            win.surface.rest_strips = True           # normally only when maximized
            if win.surface.rest_width() <= 0:
                raise RuntimeError("the play surface has no rest strips")
            win.surface.rest_strips = None
            win.fxbar.btnFx.click()                  # the FX panel opens
            if win.fx_panel is None or win.fx_panel.isModal():
                raise RuntimeError("the Reverb panel did not open as a side window")
            win.fx_panel.close()
            from synthet.about import AboutDialog, licenses_dir
            AboutDialog(win)
            if getattr(sys, "_MEIPASS", None) and licenses_dir() is None:
                raise RuntimeError("the About box cannot find the licence texts")
            return (f"main window and About box built, a strum peaks at {', '.join(heard)}, "
                    f"recordings go to {folder}; as the app opens: {firstsound.describe(first)}")
        finally:
            win.close()                  # also when a check above has failed

    def version():
        import synthet
        return synthet.__version__

    def bundle():
        root = getattr(sys, "_MEIPASS", None)
        if root is None:
            return "not a frozen build, nothing to check"
        asio = [n for _d, _s, names in os.walk(root) for n in names
                if "asio" in n.lower()]
        if asio:
            raise RuntimeError(f"ASIO builds must not be bundled: {asio}")
        from synthet import branding
        if branding.logo_path() is None:
            raise RuntimeError("the logo is missing from the bundle")
        needed = ("README.txt", "synthet-adc/LICENSE", "Python/LICENSE.txt",
                  "Qt-and-PySide6/LGPL-3.0.txt", "Qt-and-PySide6/GPL-3.0.txt",
                  "PortAudio/LICENSE.txt")
        missing = [n for n in needed
                   if not os.path.isfile(os.path.join(root, "licenses", n))]
        if missing:
            raise RuntimeError(f"licence texts missing from the bundle: {missing}")
        folders = len(os.listdir(os.path.join(root, "licenses")))
        return f"no ASIO build, licence texts present ({folders} entries)"

    def reverb():
        import numpy as np
        from synthet.reverb import Reverb
        fx = Reverb(48000)
        click = np.zeros(4800)
        click[0] = 1.0
        out = np.concatenate([fx.process(click, 1.0)] +
                             [fx.process(np.zeros(4800), 1.0) for _ in range(4)])
        tail = out[4800:]
        if not np.all(np.isfinite(out)) or not np.any(np.abs(tail) > 1e-4):
            raise RuntimeError("the reverb produced no tail")
        return f"tail peak {float(np.max(np.abs(tail))):.3f} after a click"

    def overdrive():
        import numpy as np
        from synthet.overdrive import Overdrive
        fx = Overdrive(48000)
        tone = np.sin(2 * np.pi * 220 * np.arange(4800) / 48000) * 0.4
        if fx.process(tone, 0.0) is not tone:
            raise RuntimeError("the overdrive is not a clean bypass at zero")
        driven = fx.process(tone, 1.0)
        if not np.all(np.isfinite(driven)) or np.allclose(driven, tone):
            raise RuntimeError("the overdrive did nothing at full drive")
        return f"peak {float(np.max(np.abs(driven))):.3f} from a 0.400 sine at full drive"

    check("version", version)
    check("bundle", bundle)
    check("overdrive", overdrive)
    check("reverb", reverb)
    check("portaudio", portaudio)
    check("sound", sound)
    check("libsndfile", libsndfile)
    check("midi", midi)
    check("midi file", midi_file)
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
    # sounddevice loads the ASIO build of PortAudio when this variable is set
    # to anything at all. That build is not in this download (its licence
    # does not allow it), so with the variable set sounddevice would find no
    # PortAudio and the app would start without sound.
    os.environ.pop("SD_ENABLE_ASIO", None)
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
