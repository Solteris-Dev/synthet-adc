# tests/test_gui.py
"""Constructs the full Qt app offscreen with a stubbed audio stream and
exercises the ControlBar wiring, including the synth switch and warble toggle.

Runs under pytest, or directly:  python tests/test_gui.py
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402


class DummyStream:
    def __init__(self, *a, **k): self.callback = k.get("callback")
    def start(self): pass
    def stop(self): pass
    def close(self): pass


def test_app_constructs_and_wires():
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from synthet import app as app_module
        from synthet.bitstring import BitStringSynth

        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = app_module.Main()
        win.show()
        for _ in range(5):
            qapp.processEvents()
        # Rest strips depend on the window being maximized; pin them off so
        # the pointer tests below mean the same thing on every machine.
        assert win.surface.rest_strips is None and win.surface.rest_width() == 0
        win.surface.rest_strips = False

        # ControlBar mode -> router
        win.controls.modeChanged.emit("MOUSE_PITCH")
        assert win.router.mode.name == "MOUSE_PITCH"

        # MIDI note flips the mode and syncs the combo
        class Msg:
            type = "note_on"; note = 0; velocity = 100
        win._on_midi(Msg())
        assert win.router.mode.name == "MOUSE_STRUM"
        assert win.controls.mode.currentData() == "MOUSE_STRUM"

        # Synth switch via the combo installs the bitstring bank
        idx = win.controls.synth.findText("bitstring")
        win.controls.synth.setCurrentIndex(idx)     # emits synthChanged
        out = np.zeros((256, 2), dtype=np.float32)
        win.engine._callback(out, 256, None, None)  # drain the swap command
        assert isinstance(win.engine.synth, BitStringSynth)

        # Warble checkbox reaches the synth through the queue
        win.controls.warble.setChecked(True)
        win.engine._callback(out, 256, None, None)
        assert win.engine.synth.warble_on is True

        # A key pluck makes it to the audio path
        win.surface.keyPressEvent(QtGui.QKeyEvent(
            QtCore.QEvent.KeyPress, QtCore.Qt.Key_A, QtCore.Qt.NoModifier, "a"))
        win.engine._callback(out, 256, None, None)

        # Lane combo includes the new lanes
        lanes = [win.controls.lane.itemText(i)
                 for i in range(win.controls.lane.count())]
        assert "bits" in lanes and "sustain" in lanes

        # Transport
        win.controls.playToggled.emit(True)
        assert win.engine.automation.playing is True
        win._on_record(True)
        assert win.engine.recording is True
        win._on_record(False)

        # Emergency mute wiring + the output actually goes silent
        win.controls.btnMute.setChecked(True)
        assert win.engine.muted is True
        out[:] = 0.5
        win.engine._callback(out, 256, None, None)
        assert np.all(out == 0.0), "muted engine must silence output"
        win.controls.btnMute.setChecked(False)
        assert win.engine.muted is False

        # Master volume: starts at the low default, the slider drives the engine
        from synthet.levels import DEFAULT_MASTER_PERCENT, master_amp
        assert win.prefs is None, "tests must not read or write saved settings"
        assert win.controls.volume.value() == DEFAULT_MASTER_PERCENT
        assert win.controls.volume.focusPolicy() == QtCore.Qt.NoFocus, \
            "with focus, the End key would jump the volume to full"
        assert win.engine.master == master_amp(DEFAULT_MASTER_PERCENT)
        win.controls.volume.setValue(40)
        assert win.engine.master == master_amp(40)
        win.controls.volume.setValue(0)
        assert win.engine.master == 0.0
        win.controls.volume.setValue(DEFAULT_MASTER_PERCENT)

        # The control bar wraps instead of forcing the window wide: it needs
        # less width than one row of everything, and a narrow bar takes rows.
        wrap = win.controls.wrap
        assert wrap.minimumSize().width() < wrap.sizeHint().width()
        assert len(wrap.rows(wrap.sizeHint().width())) == 1
        assert len(wrap.rows(wrap.minimumSize().width())) == wrap.count()
        assert wrap.heightForWidth(wrap.minimumSize().width()) > \
            wrap.heightForWidth(wrap.sizeHint().width())
        # A long status message is shortened, not allowed to widen the bar.
        long_text = "Saved " + "C:/a/very/long/folder/name" * 12 + "/take.wav"
        win.controls.status.setText(long_text)
        assert win.controls.status.full_text == long_text
        assert len(win.controls.status.text()) < len(long_text)
        assert win.controls.status.toolTip() == long_text
        win.controls.status.setText("")

        # Reverb panel: opens without blocking, and its controls drive the engine.
        from synthet.fx_panel import ReverbPanel, from_slider, to_slider
        from synthet import reverb as reverb_fx
        win.controls.btnFx.click()
        panel = win.fx_panel
        assert isinstance(panel, ReverbPanel) and not panel.isModal()
        for name, (default, lo, hi, *_rest) in reverb_fx.PARAMS.items():
            assert abs(from_slider(name, to_slider(name, default)) - default) <= (hi - lo) / 400
            assert panel.sliders[name].focusPolicy() == QtCore.Qt.NoFocus
        panel.sliders["decay"].setValue(panel.sliders["decay"].maximum())
        assert win.engine.reverb_params["decay"] == reverb_fx.PARAMS["decay"][2]
        panel.on.setChecked(False)
        assert win.engine.reverb_on is False
        panel.amount.setValue(500)
        win.engine._callback(out, 256, None, None)
        assert abs(win.engine.param_targets["reverb"] - 0.5) < 1e-9
        panel.btnReset.click()
        assert win.engine.reverb_params == reverb_fx.DEFAULTS
        panel.on.setChecked(True)
        # keys typed into the panel still play the instrument
        before = win.router.quality
        panel.keyPressEvent(QtGui.QKeyEvent(
            QtCore.QEvent.KeyPress, QtCore.Qt.Key_W, QtCore.Qt.NoModifier, "w"))
        assert win.router.quality == "min" != before
        win.router.quality = before
        panel.close()

        # Snap toggle reaches the router
        win.controls.snap.setChecked(True)
        assert win.router.snap is True

        # Hover-strum: a bare mouse-move (no button) plucks in MOUSE_STRUM
        win.router.set_mode("MOUSE_STRUM")

        def hover(y):
            win.surface.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(40, y),
                QtCore.Qt.NoButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier))

        hover(10); hover(260)
        win.engine._callback(out, 256, None, None)   # drain the plucks
        assert any(f > 0 for f in win.surface._flash), "hover should strum strings"

        # Coming in over the top edge and sweeping down plucks all six
        # strings, the first one included.
        win.surface._flash = [0.0] * win.surface.n
        top = QtCore.QPointF(40, 0)
        win.surface.enterEvent(QtGui.QEnterEvent(top, top, top))
        hover(win.surface.height() - 1)
        win.engine._callback(out, 256, None, None)
        assert all(f > 0 for f in win.surface._flash), \
            "a sweep that starts outside the surface plucks every string"

        # Rest strips: a strip at each side where moving plucks nothing, so a
        # hover can get from one string to a distant one.
        from synthet.surfaces import REST_MIN
        s = win.surface
        s.rest_strips = True
        rest = s.rest_width()
        lo, hi = s._strings_span()
        assert rest >= REST_MIN and lo == rest and hi == s.width() - rest
        h = s.height()
        line = [win.router.string_y(i) * h for i in range(s.n)]

        def move(x, y):
            s.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(x, y),
                QtCore.Qt.NoButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier))

        def plucked():
            got = [i for i, f in enumerate(s._flash) if f > 0]
            s._flash = [0.0] * s.n
            return got

        def enter(x, y):
            s._flash = [0.0] * s.n
            at = QtCore.QPointF(x, y)
            s.enterEvent(QtGui.QEnterEvent(at, at, at))

        # Top to bottom inside a strip, either side: silence.
        for x in (rest / 2, s.width() - rest / 2):
            enter(x, 1)
            move(x, h - 1)
            assert plucked() == [], "moving through a rest strip must not strum"

        # Down the strip to between strings 2 and 3, in over the edge, then
        # down across string 3: that string alone.
        between = (line[2] + line[3]) / 2
        enter(rest / 2, 1)
        move(rest / 2, between)
        move(lo + 40, between)
        assert plucked() == []
        move(lo + 40, line[3] + 2)
        assert plucked() == [3]
        # Back out, up the strip, in above string 0 and across it: string 0
        # alone, although the pointer passed the height of strings 1 and 2.
        move(rest / 2, line[3] + 2)
        move(rest / 2, 1)
        move(lo + 40, 1)
        move(lo + 40, line[0] + 2)
        assert plucked() == [0]

        # One fast diagonal move from the strip in over the strings. A string
        # whose height it passed while still over the strip is not plucked;
        # one it reached after crossing the edge is.
        enter(rest / 2, line[1] - 6)            # just above string 1, in the strip
        # crosses the edge half way along; string 1's height at a quarter
        move(lo + (lo - rest / 2), line[1] - 6 + 24)
        assert plucked() == [], "passed string 1's height over the strip, not over the string"
        enter(rest / 2, line[4] - 18)
        # crosses the edge half way along; string 4's height at three quarters
        move(lo + (lo - rest / 2), line[4] - 18 + 24)
        assert plucked() == [4], "a quick diagonal entry must not skip the string"
        # Out over the far strip in one move: the stroke ends at the edge.
        enter(hi - 10, line[2] - 5)
        move(hi + 10, line[2] + 5)              # crosses the edge and the line together
        assert plucked() in ([], [2])           # exactly on the corner: either is right
        move(hi + 10, h - 1)
        assert plucked() == [], "nothing plucks once the pointer is out in the strip"

        # Only for hover strumming with the mouse, and off by default here.
        win.router.hover_strum = False
        assert s.rest_width() == 0
        win.router.hover_strum = True
        win.router.set_mode("MOUSE_PITCH")
        assert s.rest_width() == 0
        win.router.set_mode("MOUSE_STRUM")
        assert s.rest_width() == rest
        s.rest_strips = None
        assert s.rest_width() == 0, "an ordinary window has no rest strips"
        s.rest_strips = False
        win.router.pointer_released("mouse")
        s._flash = [0.0] * s.n

        # Settings dialog constructs and its controls drive the router live.
        from synthet.settings import SettingsDialog
        dlg = SettingsDialog(win.router)
        dlg.hover.setChecked(False)
        assert win.router.hover_strum is False
        dlg.bend.setValue(7)
        assert win.router.pitch_range == 7.0

        # The About box hangs off Settings and constructs from source.
        from synthet import __version__
        from synthet.about import AboutDialog
        assert hasattr(dlg, "btnAbout")
        about = AboutDialog(dlg)
        assert __version__ in about.findChild(QtWidgets.QLabel).text()

        # With hover-strum off, a bare hover no longer strums.
        win.surface._flash = [0.0] * win.surface.n
        win.router.pointer_released("mouse")
        hover(10); hover(260)
        win.engine._callback(out, 256, None, None)
        assert all(f == 0 for f in win.surface._flash), \
            "hover must not strum when hover-strum is disabled"

        # ...but a click-drag still does.
        win.surface.mousePressEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonPress, QtCore.QPointF(40, 10),
            QtCore.Qt.LeftButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier))
        win.surface.mouseMoveEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove, QtCore.QPointF(40, 260),
            QtCore.Qt.LeftButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier))
        win.engine._callback(out, 256, None, None)
        assert any(f > 0 for f in win.surface._flash), "click-drag should still strum"

        # Tuning editor: preset and per-string edits reach the engine live.
        assert hasattr(win.controls, "btnTuning")
        from synthet.tuning import TuningDialog, PRESETS
        tdlg = TuningDialog(win.engine)
        tdlg.preset.setCurrentIndex(tdlg.preset.findText("Drop D (DADGBE)"))
        tdlg._on_preset(0)                            # activated is user-only; call slot
        win.engine._callback(out, 256, None, None)
        assert win.engine.tuning == PRESETS["Drop D (DADGBE)"]
        assert list(win.engine.synth.base) == PRESETS["Drop D (DADGBE)"]
        low = tdlg.combos[0]
        low.setCurrentIndex(low.findData(win.engine.tuning[0] + 1))   # +1 semitone
        win.engine._callback(out, 256, None, None)
        assert win.engine.tuning[0] == PRESETS["Drop D (DADGBE)"][0] + 1
        assert tdlg.preset.currentText() == "Custom"  # no longer a named preset

        win.close()
    finally:
        sd.OutputStream = orig


if __name__ == "__main__":
    test_app_constructs_and_wires()
    print("test_app_constructs_and_wires: OK")
