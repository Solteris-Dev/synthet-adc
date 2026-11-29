"""Make a video of a demo: the app's own window, playing itself, with its sound.

    python examples/render_demo_video.py out.mp4              # the tour
    python examples/render_demo_video.py out.mp4 song.mid     # a MIDI file
    python examples/render_demo_video.py out.mp4 mine.json    # a list of steps

Nothing is captured from the screen and nothing has to be played by hand: the
window is built but never shown, the demo is carried out on a clock this
script turns, each frame is the window's own drawing and the sound is what
the engine made for exactly that stretch of time. So a change to the app, or
to the demo's list, is one more run of this, and the video is in step with
the app again.

Needs `ffmpeg` on the PATH (or its full path in the FFMPEG environment
variable), and a desktop to take the fonts from. The demo's own length sets
the video's.
"""
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

FPS = 30
# The clock is turned this many times for each frame of the video, so that a
# pluck lands within a few milliseconds of its time and not on a frame.
STEPS_A_FRAME = 4
SIZE = (1280, 660)
# Frames after the demo is over, so that the video does not end on a cut.
TAIL_SECONDS = 0.6


class _NoStream:
    """The sound card is not asked for anything: the engine is run by hand."""
    def __init__(self, *args, **kwargs): pass
    def start(self): pass
    def stop(self): pass
    def close(self): pass


class _Clock:
    now = 1000.0
    def perf_counter(self): return self.now


def render(target, source=None, ffmpeg=None):
    ffmpeg = ffmpeg or os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg was not found: put it on the PATH, or its path in FFMPEG")

    import soundfile as sf
    from PySide6 import QtCore, QtWidgets
    from synthet import app as app_module, audio_engine, demo, surfaces

    steps = demo.load(source) if source else None
    audio_engine.sd.OutputStream = _NoStream
    app_module.LOW_LATENCY = False
    # The status line names the sound device. In a video that is to be
    # shown to others it is not to be the name of whatever this machine has.
    audio_engine._device_name = lambda device=None: "Speakers"

    class _NoMidi(app_module.MidiIn):          # the machine's MIDI port is left alone
        def open(self, name=None): return False

    app_module.MidiIn = _NoMidi
    qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    clock = surfaces.time = _Clock()
    win = app_module.Main()
    win.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
    win.resize(*SIZE)
    win.show()
    for _ in range(5):
        qapp.processEvents()
    if not win.start_demo(steps):
        raise SystemExit("the demo did not start")
    player = win.surface.guide
    print(f"{player.name}: {player.seconds:.0f} seconds at {FPS} frames a second", flush=True)

    engine, surface = win.engine, win.surface
    block = engine.sr // (FPS * STEPS_A_FRAME)
    out = np.zeros((block, 2), dtype=np.float32)
    sound, frames, tail = [], 0, int(TAIL_SECONDS * FPS)
    folder = tempfile.mkdtemp(prefix="synthet-demo-")
    try:
        while surface.guide is not None or tail > 0:
            if surface.guide is None:
                tail -= 1
            for _ in range(STEPS_A_FRAME):
                clock.now += 1.0 / (FPS * STEPS_A_FRAME)
                surface._tick()
                engine._callback(out, block, None, None)
                sound.append(out.copy())
            qapp.processEvents()
            win.grab().save(os.path.join(folder, f"{frames:06d}.png"))
            frames += 1
            if frames > FPS * 60 * 20:
                raise SystemExit("the demo ran past twenty minutes: stopped")
        wav = os.path.join(folder, "sound.wav")
        sf.write(wav, np.concatenate(sound, axis=0), engine.sr)
        done = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-framerate", str(FPS),
             "-i", os.path.join(folder, "%06d.png"), "-i", wav,
             "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
             "-shortest", "-movflags", "+faststart", target],
            capture_output=True, text=True)
        if done.returncode != 0:
            raise SystemExit(f"ffmpeg could not make the video:\n{done.stderr.strip()}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    peak = max(float(np.abs(block_).max()) for block_ in sound)
    print(f"{target}: {frames} frames, {frames / FPS:.1f} seconds, sound peak {peak:.2f}"
          f"{' (SILENT)' if peak < 1e-4 else ''}, faults {engine.faults}", flush=True)
    win.close()
    return 0 if peak >= 1e-4 and engine.faults == 0 else 1


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        sys.exit(2)
    sys.exit(render(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
