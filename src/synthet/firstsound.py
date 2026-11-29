# firstsound.py
"""What a newcomer's first moves sound like, measured.

The level tests play the loudest thing there is: every string flat out, the
volume at 100, straight into the engine. That is the right test for "can it
be too loud", and it says nothing about someone who has just opened the
window, moves the mouse slowly over the strings, clicks one, presses a key.
In the first two downloads that person got next to nothing (a click and
every key were silent in the opening mode, and a slow sweep came out 20 to
45 dB under ordinary audio), and no test noticed.

So this plays those moves the way they arrive: through the play surface's
own mouse and key handlers, with the volume, the mode and the synth the app
opens on, and measures what the sound card would be given.

`measure(win)` needs a main window whose audio stream is a stand-in (it
makes the blocks itself, which a live sound card would be doing at the same
time). It is used by tests/test_gui.py and by the built exe's self-test.
"""
import math
from collections import namedtuple

import numpy as np
from PySide6 import QtCore, QtGui

from . import surfaces

BLOCK = 256

# The least each move may peak at, in dBFS at the sound card, with the app
# as it opens. THESE ARE NOT TARGETS. They sit about 4 dB under what was
# measured, so that the first sound cannot get quieter without a test
# failing. Whether it is loud enough is for ears to decide, and when the
# opening levels are raised these floors should be raised after them.
# (Measured 2026-11-28, with the app opening at full volume and the koto cut
# 3 dB: the koto -14 for a slow sweep, -19 for a click and for a number key,
# -5 for the 7 key, which plucks all six strings at once; a slow sweep on
# the strings -31 and on the Bitstring -43. Earlier the same day, opening at
# 70% and before the cut, each was 9 dB lower on the koto and 12 dB lower on
# the other two.)
FLOORS = {
    ("slow sweep", "modulokoto"): -18.0,
    ("click on a string", "modulokoto"): -23.0,
    ("the 4 key", "modulokoto"): -23.0,
    ("the 7 key, all the strings", "modulokoto"): -9.0,
    ("slow sweep", "strings"): -35.0,
    ("slow sweep", "bitstring"): -47.0,
}

# One thing that was played: which move, on which synth, the strings it
# plucked in order, and the peak that reached the sound card (dBFS; None for
# digital silence).
Heard = namedtuple("Heard", "move synth plucks peak_db")


class _Clock:
    """Stands in for the `time` module in surfaces.py, so that a sweep can
    take a second and a half as far as the surface knows without the test
    taking that long."""
    def __init__(self):
        self.now = 1000.0

    def perf_counter(self):
        return self.now


def _mouse(kind, x, y, button, held):
    at = QtCore.QPointF(x, y)
    return QtGui.QMouseEvent(kind, at, at, button, held, QtCore.Qt.NoModifier)


def _render(engine, seconds, peak):
    """Make `seconds` of audio the way the sound card would ask for it."""
    out = np.zeros((BLOCK, 2), dtype=np.float32)
    for _ in range(int(seconds * engine.sr / BLOCK) + 1):
        engine._callback(out, BLOCK, None, None)
        peak[0] = max(peak[0], float(np.max(np.abs(out))))


def _silence(engine):
    """Stop whatever is ringing, so each move is measured by itself."""
    hush = [0.0]
    engine.set_mute(True)
    _render(engine, 0.01, hush)
    engine.set_mute(False)
    _render(engine, 0.01, hush)


def _fresh_gesture(surface):
    """The cursor as it is before a move: nowhere in particular."""
    surface._last["mouse"] = None
    surface._arriving["mouse"] = False
    surface.router.pointer_released("mouse")


def _slow_sweep(win, clock, peak, seconds=1.5):
    """The cursor goes down over every string, with no button held."""
    surface = win.surface
    x, h = surface.width() / 2.0, surface.height()
    steps = int(seconds * 60)
    none = QtCore.Qt.NoButton
    for k in range(steps + 1):
        y = 2 + (h - 4) * k / steps
        surface.mouseMoveEvent(_mouse(QtCore.QEvent.MouseMove, x, y, none, none))
        clock.now += seconds / steps
        _render(win.engine, seconds / steps, peak)


def _click(win, clock, peak):
    """The cursor comes to rest between two strings, moves onto one and
    clicks it."""
    surface = win.surface
    x = surface.width() / 2.0
    rows = surface._string_rows()
    row = rows[len(rows) // 2]
    none, left = QtCore.Qt.NoButton, QtCore.Qt.LeftButton
    surface.mouseMoveEvent(_mouse(QtCore.QEvent.MouseMove, x, row - 3, none, none))
    clock.now += 0.5
    surface.mousePressEvent(_mouse(QtCore.QEvent.MouseButtonPress, x, row - 2, left, left))
    clock.now += 0.1
    surface.mouseReleaseEvent(_mouse(QtCore.QEvent.MouseButtonRelease, x, row - 2, left, none))


def _number_key(win, clock, peak):
    """The 4 key, in the mode the app opens in."""
    win.surface.keyPressEvent(QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_4, QtCore.Qt.NoModifier, "4"))


def _strum_all_key(win, clock, peak):
    """The 7 key, in the mode the app opens in: all six strings at once."""
    win.surface.keyPressEvent(QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress, QtCore.Qt.Key_7, QtCore.Qt.NoModifier, "7"))


def measure(win):
    """Play a newcomer's first moves on `win` and return what was heard, a
    list of `Heard`. The opening synth gets all of them; the other synths a
    slow sweep each. The window is left on the synth and mode it was on."""
    engine, surface, router = win.engine, win.surface, win.router
    opening_synth, opening_mode = engine.synth_name, router.mode
    strips, real_time = surface.rest_strips, surfaces.time
    clock = surfaces.time = _Clock()
    plucked = []
    real_pluck = engine.pluck

    def counting_pluck(string, *args, **kwargs):
        plucked.append(string)
        return real_pluck(string, *args, **kwargs)

    def take(move, play):
        _silence(engine)
        _fresh_gesture(surface)
        del plucked[:]
        peak = [0.0]
        play(win, clock, peak)
        _render(engine, 0.5, peak)                 # and let it ring a little
        db = 20.0 * math.log10(peak[0]) if peak[0] > 0.0 else None
        return Heard(move, engine.synth_name, tuple(plucked), db)

    def pick(synth):
        if engine.synth_name != synth:
            win.controls.synths[synth].click()     # as the player would
        _render(engine, 0.01, [0.0])               # the switch lands in a block

    engine.pluck = counting_pluck
    surface.rest_strips = False                    # they depend on the window's size
    heard = []
    try:
        heard.append(take("slow sweep", _slow_sweep))
        heard.append(take("click on a string", _click))
        heard.append(take("the 4 key", _number_key))
        heard.append(take("the 7 key, all the strings", _strum_all_key))
        router.set_mode(opening_mode)
        for synth in win.controls.synths:
            if synth != opening_synth:
                pick(synth)
                heard.append(take("slow sweep", _slow_sweep))
    finally:
        router.set_mode(opening_mode)
        pick(opening_synth)
        _silence(engine)
        del engine.pluck                           # the engine's own again
        surface.rest_strips = strips
        surfaces.time = real_time
    return heard


def problems(heard, n_strings=6):
    """What is wrong with what `measure` heard, as sentences; [] if nothing.
    Each move has to pluck what it should, and be heard above its floor."""
    expected = {"slow sweep": tuple(range(n_strings)),
                "click on a string": (n_strings // 2,),
                "the 4 key": (3,),
                "the 7 key, all the strings": tuple(range(n_strings))}
    wrong = []
    for h in heard:
        what = f"{h.move} on {h.synth}"
        if h.plucks != expected[h.move]:
            wrong.append(f"{what} plucked {list(h.plucks)}, not {list(expected[h.move])}")
        floor = FLOORS.get((h.move, h.synth))
        if h.peak_db is None:
            wrong.append(f"{what} made no sound")
        elif floor is not None and h.peak_db < floor:
            wrong.append(f"{what} peaked at {h.peak_db:.1f} dBFS, under its floor of {floor:.0f}")
    return wrong


def describe(heard):
    """What was heard, in one line, for a report."""
    return ", ".join(
        f"{h.move} on {h.synth} " + ("silent" if h.peak_db is None else f"{h.peak_db:.0f} dBFS")
        for h in heard)
