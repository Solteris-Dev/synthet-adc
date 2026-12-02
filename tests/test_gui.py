# tests/test_gui.py
"""Constructs the full Qt app offscreen with a stubbed audio stream and
exercises the ControlBar wiring, including the synth switch and warble toggle.

Runs under pytest, or directly:  python tests/test_gui.py
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from synthet import app as _app  # noqa: E402
from synthet import audio_engine  # noqa: E402
from synthet.audio_engine import sd  # noqa: E402

# The app asks for a low-latency sound system where there is one. Whether
# there is depends on the machine running the tests, so here the app does not
# ask, except in the test that is about it. (Switched off in the app, not in
# the engine: this file may share a process with tests/test_core.py, whose
# engine tests must find the engine as it is.)
_app.LOW_LATENCY = False


# Nor do the tests open the machine's MIDI port: like the sound card, whether
# there is one, and whether another program has it, is the machine's affair.
# (It is more than tidiness. On a machine whose MIDI port could be opened,
# this file crashed in Qt's event loop at about its fourteenth window, with
# the port opened and closed by each one. Why is not known: thirty windows
# in a row, or thirty opens of the port, do not crash.)
class _NoMidiPort(_app.MidiIn):
    def open(self):
        return False


_app.MidiIn = _NoMidiPort

# Nor do they read the machine's Caps Lock (the snarl by hand follows it):
# a light left on would change what a strum does. Here a press toggles it.
from synthet import surfaces as _surfaces  # noqa: E402
_surfaces.caps_lock_state = lambda: None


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

        # With MIDI notes set to switch the mode, as they did at first, a
        # note flips the mode and syncs the combo. (As it comes they play the
        # strings: see the MIDI keyboard checks further down.)
        class Msg:
            type = "note_on"; note = 0; velocity = 100
        win.set_midi_plays(False)
        win._on_midi(Msg())
        assert win.router.mode.name == "MOUSE_STRUM"
        assert win.controls.mode.currentData() == "MOUSE_STRUM"
        win.set_midi_plays(True)

        # The synths are buttons, the Modulo Koto first and the one the app
        # opens on, the Bitstring right beside it.
        from synthet.modulokoto import ModuloKotoSynth
        from synthet.surfaces import DEFAULT_SYNTH, SYNTH_BUTTONS
        assert [name for name, _label, _tip in SYNTH_BUTTONS][:2] == ["modulokoto", "bitstring"]
        assert set(win.controls.synths) == set(win.engine.SYNTHS)
        assert DEFAULT_SYNTH == "modulokoto" == win.controls.synth_name() == win.engine.synth_name
        assert isinstance(win.engine.synth, ModuloKotoSynth)
        assert all(b.focusPolicy() == QtCore.Qt.NoFocus and b.toolTip()
                   for b in win.controls.synths.values())

        def pick_synth(name):
            win.controls.synths[name].click()       # emits synthChanged
            win.engine._callback(out, 256, None, None)   # the swap lands here

        # A synth button installs that bank
        out = np.zeros((256, 2), dtype=np.float32)
        pick_synth("bitstring")
        assert isinstance(win.engine.synth, BitStringSynth)
        assert win.controls.synth_name() == "bitstring"
        # Clicking the synth that is already selected does nothing: the bank
        # (and anything ringing on it) is left alone.
        same_bank = win.engine.synth
        pick_synth("bitstring")
        assert win.engine.synth is same_bank
        # ...and a session load can show a synth without re-emitting
        win.controls.set_synth_display("strings")
        assert win.controls.synth_name() == "strings" and win.engine.synth_name == "bitstring"
        win.controls.set_synth_display("bitstring")

        # Warble checkbox reaches the synth through the queue
        win.controls.warble.setChecked(True)
        win.engine._callback(out, 256, None, None)
        assert win.engine.synth.warble_on is True

        # A key pluck makes it to the audio path
        win.surface.keyPressEvent(QtGui.QKeyEvent(
            QtCore.QEvent.KeyPress, QtCore.Qt.Key_A, QtCore.Qt.NoModifier, "a"))
        win.engine._callback(out, 256, None, None)

        # Lane buttons in the strip above the envelopes: one per lane, and
        # picking one switches the lane the editor works on.
        from synthet.surfaces import LANE_NAMES
        assert tuple(win.fxbar.lanes) == LANE_NAMES
        assert "bits" in LANE_NAMES and "sustain" in LANE_NAMES
        assert LANE_NAMES[-1] == "snarl" and len(LANE_NAMES) == 7
        assert win.fxbar.lane() == win.envelope.active_lane == "gain"
        assert "Right-drag" in win.envelope.toolTip() and "Ctrl+Z" in win.envelope.toolTip()
        win.fxbar.lanes["reverb"].click()
        assert win.envelope.active_lane == "reverb" and win.fxbar.lane() == "reverb"
        win.fxbar.lanes["gain"].click()
        assert all(b.focusPolicy() == QtCore.Qt.NoFocus for b in win.fxbar.lanes.values())
        assert win.fxbar.wrap.minimumSize().width() < win.fxbar.wrap.sizeHint().width()
        # Only real options are on show. A lane the synth does not use has no
        # button and its curve is not drawn: the bitstring has no overdrive,
        # strings have no bit depth. Warble is there only where it exists.
        def shown():
            return [n for n, b in win.fxbar.lanes.items() if not b.isHidden()]

        assert "drive" not in shown() and "bits" in shown()      # bitstring
        assert "snarl" not in shown(), "the snarl lane is the koto's alone"
        assert not win.controls.warble.isHidden()
        win.fxbar.lanes["bits"].click()
        assert win.envelope.active_lane == "bits"
        pick_synth("strings")
        assert "bits" not in shown() and "drive" in shown()
        assert win.envelope.hidden_lanes == {"bits", "snarl"}
        # the lane being edited went away: the editor moves to one that is shown
        assert win.fxbar.lane() == win.envelope.active_lane == shown()[0] == "gain"
        assert win.controls.warble.isHidden()
        pick_synth("modulokoto")
        assert "drive" not in shown() and "bits" in shown()
        assert shown()[-1] == "snarl" and win.envelope.hidden_lanes == {"drive"}
        win.fxbar.lanes["snarl"].click()
        assert win.envelope.active_lane == "snarl"
        assert "snarl" in win.fxbar.lanes["snarl"].toolTip().lower()
        assert not win.controls.warble.isHidden()
        pick_synth("bitstring")
        assert win.envelope.hidden_lanes == {"drive", "snarl"}
        assert win.fxbar.lane() == win.envelope.active_lane == "gain", \
            "the snarl lane went away with the koto: the editor moves on"
        win.fxbar.lanes["gain"].click()

        # Transport: Play loops the envelopes, and lives beside them
        win.fxbar.btnPlay.setChecked(True)
        assert win.engine.automation.playing is True
        win._on_record(True)
        assert win.engine.recording is True
        win._on_record(False)
        assert win.controls.status.full_text == "Nothing recorded"

        # A take is not lost when saving it fails: the player is asked for
        # another place, and if they give up it is still kept.
        import os
        import tempfile
        import soundfile as sf
        folder = tempfile.mkdtemp()
        real_new_path, real_ask = app_module._new_take_path, win._ask_take_path
        app_module._new_take_path = lambda: folder          # a folder: cannot be written
        asked = []
        try:
            def record_a_bit():
                win._on_record(True)
                win.engine.pluck(0, 1.0)
                for _ in range(10):
                    win.engine._callback(out, 256, None, None)

            rescued = os.path.join(folder, "rescued")       # typed without .wav
            win._ask_take_path = lambda path, exc: asked.append(path) or rescued
            record_a_bit()
            win._on_record(False)
            assert asked == [folder]
            assert win.controls.status.full_text == f"Saved {rescued}.wav"
            assert sf.info(rescued + ".wav").frames == 10 * 256

            win._ask_take_path = lambda path, exc: ""       # the player cancels
            record_a_bit()
            win._on_record(False)
            assert win.controls.status.full_text.startswith("Take not saved")
            assert win.engine.has_take(), "cancelling must not throw the take away"
            later = os.path.join(folder, "later.wav")
            win._save_take(later)
            assert sf.info(later).frames == 10 * 256 and not win.engine.has_take()
        finally:
            app_module._new_take_path, win._ask_take_path = real_new_path, real_ask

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
        assert 1 < len(wrap.rows(wrap.minimumSize().width())) <= wrap.count()
        assert wrap.heightForWidth(wrap.minimumSize().width()) > \
            wrap.heightForWidth(wrap.sizeHint().width())
        # A long status message is shortened, not allowed to widen the bar.
        long_text = "Saved " + "C:/a/very/long/folder/name" * 12 + "/take.wav"
        win.controls.status.setText(long_text)
        assert win.controls.status.full_text == long_text
        assert len(win.controls.status.text()) < len(long_text)
        assert win.controls.status.toolTip() == long_text
        win.controls.status.setText("")

        # FX panel: opens without blocking, one tab per effect, and its
        # controls drive the engine.
        from synthet.fx_panel import FxPanel, from_slider, to_slider
        from synthet import overdrive as drive_fx, reverb as reverb_fx
        win.fxbar.btnFx.click()
        panel = win.fx_panel
        assert isinstance(panel, FxPanel) and not panel.isModal()
        assert [panel.tabs.tabText(i) for i in range(panel.tabs.count())] == \
            ["Overdrive", "Reverb"]
        for tab, module in ((panel.overdrive, drive_fx), (panel.reverb, reverb_fx)):
            for name, spec in module.PARAMS.items():
                default, lo, hi = spec[:3]
                log = name in tab.log_scaled
                back = from_slider(spec, to_slider(spec, default, log), log)
                assert abs(back - default) <= (hi - lo) / 400
                assert tab.sliders[name].focusPolicy() == QtCore.Qt.NoFocus
        rev = panel.reverb
        rev.sliders["decay"].setValue(rev.sliders["decay"].maximum())
        assert win.engine.reverb_params["decay"] == reverb_fx.PARAMS["decay"][2]
        rev.on.setChecked(False)
        assert win.engine.reverb_on is False
        rev.amount.setValue(500)
        win.engine._callback(out, 256, None, None)
        assert abs(win.engine.param_targets["reverb"] - 0.5) < 1e-9
        rev.btnReset.click()
        assert win.engine.reverb_params == reverb_fx.DEFAULTS
        rev.on.setChecked(True)

        # Overdrive tab. The bank here is bitstring, where it never runs: the
        # tab says so and the drive lane's button is greyed.
        drv = panel.overdrive
        assert drv.on is None                        # no switch: the lane at 0 is off
        panel._poll()
        assert "bitstring" in drv.note.text() and "off" in drv.note.text()
        assert win.fxbar.lanes["drive"].isHidden()
        drv.sliders["tone"].setValue(0)
        assert win.engine.drive_params["tone"] == drive_fx.PARAMS["tone"][1]
        drv.btnReset.click()
        assert win.engine.drive_params == drive_fx.DEFAULTS
        pick_synth("strings")
        panel._poll()
        assert "off" not in drv.note.text() and not win.fxbar.lanes["drive"].isHidden()
        strings_drive = win.engine.SYNTHS["strings"].DEFAULTS["drive"]
        assert drv.amount.value() == round(strings_drive * 1000)
        drv.amount.setValue(800)
        win.engine._callback(out, 256, None, None)
        assert abs(win.engine.param_targets["drive"] - 0.8) < 1e-9
        pick_synth("bitstring")
        assert win.engine.param_targets["drive"] == 0.0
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
        assert any(__version__ in label.text()
                   for label in about.findChildren(QtWidgets.QLabel))

        # The logo: shown whole in the About box, and its middle square is
        # the window icon and the exe's .ico, in every size from one picture.
        import os
        import tempfile
        from synthet import branding
        logo = branding.logo_path()
        assert logo and os.path.isfile(logo), "the logo ships in icons-and-assets/"
        assert about.logo is not None and not about.logo.pixmap().isNull()
        assert about.logo.pixmap().width() == QtGui.QImage(logo).width()
        icon = branding.app_icon()
        assert sorted(s.width() for s in icon.availableSizes()) == list(branding.ICON_SIZES)
        assert all(s.width() == s.height() for s in icon.availableSizes())
        ico = os.path.join(tempfile.mkdtemp(), "app.ico")
        assert branding.write_ico(ico) is True
        reader = QtGui.QImageReader(ico)
        assert reader.imageCount() == len(branding.ICON_SIZES)
        # with no logo there is simply no icon, and nothing is written
        assert branding.app_icon("no-such-file.png").isNull()
        assert branding.write_ico(ico + "2", "no-such-file.png") is False
        assert not os.path.exists(ico + "2")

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
        # What the chord keys play on the tuning is chosen here too: the
        # standard finger placements, as it comes, or the named chord.
        assert tdlg.chords.count() == 2 and tdlg.chords.currentData() is False
        assert "standard finger placements" in tdlg.chords.currentText()
        assert "Open G" in tdlg.chords.toolTip()
        tdlg.chords.setCurrentIndex(1)
        win.engine._callback(out, 256, None, None)
        assert win.engine.fit_chords is True and win.engine._fit_live is True
        again = TuningDialog(win.engine)                # kept: its widgets go with it
        assert again.chords.currentData() is True, "opened again, the window forgot the choice"
        tdlg.chords.setCurrentIndex(0)
        win.engine._callback(out, 256, None, None)
        assert win.engine.fit_chords is False and win.engine._fit_live is False
        # A preset brings the choice that suits it: the named chord for the
        # tunings that are themselves a chord (nobody plays standard shapes
        # on those), the finger placements for the rest. Setting a string by
        # hand leaves the choice alone, and it can be changed afterwards.
        from synthet.tuning import OPEN_TUNINGS
        custom = list(win.engine.tuning)

        def choose(name):
            tdlg.preset.setCurrentIndex(tdlg.preset.findText(name))
            tdlg._on_preset(0)
            win.engine._callback(out, 256, None, None)
            assert win.engine.tuning == PRESETS[name], name
            return win.engine.fit_chords

        assert set(OPEN_TUNINGS) < set(PRESETS) and len(OPEN_TUNINGS) == 3
        for name in PRESETS:
            assert choose(name) is (name in OPEN_TUNINGS), name
            assert tdlg.chords.currentData() is (name in OPEN_TUNINGS), name
            assert win.engine._fit_live is (name in OPEN_TUNINGS), name
        assert choose("Open G (DGDGBD)") is True
        win.engine.set_chord(55, "maj")                 # G on open G: the open strings
        win.engine._callback(out, 256, None, None)
        assert list(win.engine.synth.base) == PRESETS["Open G (DGDGBD)"]
        low.setCurrentIndex(low.findData(win.engine.tuning[0] + 1))
        assert tdlg.preset.currentText() == "Custom" and tdlg.chords.currentData() is True
        tdlg.chords.setCurrentIndex(0)                  # the player's say comes last
        win.engine._callback(out, 256, None, None)
        assert win.engine.fit_chords is False
        assert choose("Open D (DADF#AD)") is True and choose("Drop D (DADGBE)") is False
        win.engine.set_tuning(custom)                   # as the checks above left it
        win.engine._callback(out, 256, None, None)
        assert win.engine.tuning == custom and win.engine.fit_chords is False

        # --- a MIDI keyboard: its notes play the strings, or switch the mode ---
        from types import SimpleNamespace as Msg
        assert win.midi_plays is True, "as it comes, MIDI notes play"
        pick_synth("modulokoto")
        mode_before = win.router.mode
        win.surface._flash = [0.0] * 6
        win._on_midi(Msg(type="note_on", note=70, velocity=90))
        win.engine._callback(out, 256, None, None)
        assert win.router.mode is mode_before, "a note switched the mode"
        assert win.engine.synth._held.count(70) == 1 and win.midi_notes.held() == [70]
        string = win.engine.synth._held.index(70)
        assert win.surface._flash[string] > 0, "the string a MIDI note plays lights up"
        assert win.surface._pitch_label == "A#4"
        win._on_midi(Msg(type="note_off", note=70, velocity=0))
        win.engine._callback(out, 256, None, None)
        assert win.engine.synth.voices[string].evaporating and win.midi_notes.held() == []
        # Controller 80 steps through the modes whichever way it is set.
        win._on_midi(Msg(type="control_change", control=80, value=127))
        assert win.router.mode is not mode_before
        win.router.set_mode(mode_before)
        # The swap is in Settings. Switching lets go of whatever is held.
        win._on_midi(Msg(type="note_on", note=60, velocity=90))
        mdlg = SettingsDialog(win.router, surface=win.surface, envelope=win.envelope, midi=win)
        assert mdlg.midi_plays.isChecked() and "switches the input mode" in mdlg.midi_plays.toolTip()
        mdlg.midi_plays.setChecked(False)
        assert win.midi_plays is False and win.midi_notes.held() == []
        win.engine._callback(out, 256, None, None)
        held_before = list(win.engine.synth._held)
        win._on_midi(Msg(type="note_on", note=61, velocity=90))     # 61 % 3 == 1
        win.engine._callback(out, 256, None, None)
        assert win.router.mode is list(type(mode_before))[1], "switched off, a note picks the mode again"
        assert win.engine.synth._held == held_before, "and plays nothing"
        mdlg.midi_plays.setChecked(True)
        assert win.midi_plays is True
        win.router.set_mode(mode_before)
        assert SettingsDialog(win.router).midi_plays is None, "no MIDI row without the app"
        pick_synth("bitstring")

        # --- the Controls window: every control listed, keys changeable ---
        from PySide6.QtTest import QTest
        from synthet import keymap as km
        from synthet.controls import ControlsDialog
        from synthet.input_router import MODE_LABELS, Mode
        from synthet.surfaces import _mode_hint
        keys = win.router.keymap
        assert keys.is_default()
        changes = []
        cd = ControlsDialog(keys, win)
        cd.changed.connect(lambda: changes.append(1))
        assert set(cd.buttons) == {a for a, _l, _c, _k in km.ACTIONS}
        assert cd.buttons["root_1"].text() == "A" and cd.buttons["choke"].text() == "Space"
        assert all(b.focusPolicy() == QtCore.Qt.NoFocus for b in cd.buttons.values())
        shown = " ".join(w.text() for w in cd.findChildren(QtWidgets.QLabel))
        for expected in (*MODE_LABELS.values(), "Experimental", "Ctrl+Z", "F1",
                         "Right-drag", "Mouse wheel", "Esc"):
            assert expected in shown, f"the Controls window should mention {expected}"

        # Keys go straight to the dialog here. Sent through the application
        # they would also meet the main window's shortcuts (F1 opens a second,
        # modal, Controls window), which a real modal dialog is shielded from.
        def key(code, text=""):
            cd.keyPressEvent(QtGui.QKeyEvent(
                QtCore.QEvent.KeyPress, code, QtCore.Qt.NoModifier, text))

        # Click a key's button, press the new key: it is bound, and the key
        # that was displaced takes the old one.
        cd.buttons["pluck_1"].click()
        assert cd.buttons["pluck_1"].text() == "press a key…"
        key(QtCore.Qt.Key_6, "6")
        assert keys.key("pluck_1") == "6" and keys.key("pluck_6") == "1"
        assert cd.buttons["pluck_1"].text() == "6" and cd.buttons["pluck_6"].text() == "1"
        assert changes == [1] and "Pluck string 6" in cd.note.text()
        # Space and an arrow key can be bound; Esc cancels; a fixed key is refused.
        cd.buttons["root_1"].click()
        key(QtCore.Qt.Key_Space, " ")
        assert keys.key("root_1") == "Space"
        cd.buttons["root_2"].click()
        key(QtCore.Qt.Key_Up)
        assert keys.key("root_2") == "Up"
        cd.buttons["root_3"].click()
        key(QtCore.Qt.Key_Escape)
        assert keys.key("root_3") == "D" and cd._listening is None
        cd.buttons["root_3"].click()
        key(QtCore.Qt.Key_F1)
        assert keys.key("root_3") == "D" and cd._listening == "root_3"
        assert "F1" in cd.note.text()
        key(QtCore.Qt.Key_Shift)                      # a bare modifier: still waiting
        assert cd._listening == "root_3"
        key(QtCore.Qt.Key_Escape)
        assert cd._listening is None

        # The instrument plays with the new keys straight away, and the
        # Controls reference shows the active bindings.
        win.router.set_mode("MOUSE_STRUM")
        assert cd.buttons["root_1"].text() == "Space" and cd.buttons["root_2"].text() == "Up"
        win.surface.setFocus()
        played = []
        real_chord = win.engine.set_chord
        win.engine.set_chord = lambda root, quality="maj", ring_out=False: played.append(root)
        try:
            QTest.keyClick(win.surface, QtCore.Qt.Key_A)        # no longer bound
            assert played == []
            QTest.keyClick(win.surface, QtCore.Qt.Key_Up)       # a key with no character
            QTest.keyClick(win.surface, QtCore.Qt.Key_Space)
            assert len(played) == 2 and played[0] != played[1]
        finally:
            win.engine.set_chord = real_chord

        # Default keys puts everything back.
        cd.btnDefaults.click()
        assert keys.is_default() and cd.buttons["root_1"].text() == "A"
        assert cd.buttons["root_2"].text() == "S"
        assert len(changes) == 4
        pitch_keys = km.KeyMap()
        pitch_keys.bind("pluck_1", "Up")
        assert "Press Up to play" in _mode_hint(Mode.MOUSE_PITCH, pitch_keys)
        assert "Hold the left button" in _mode_hint(Mode.MOUSE_STRUM, keys, hover=False)
        cd.close()
        # Settings has the way in.
        opened = []
        sdlg = SettingsDialog(win.router, on_controls=lambda: opened.append(1))
        sdlg.btnControls.click()
        assert opened == [1] and SettingsDialog(win.router).btnControls is None

        # --- on-screen text: optional, and never written across a string ---
        s, panel_ed = win.surface, win.envelope
        assert s.show_readout and s.show_hints and panel_ed.show_help
        assert SettingsDialog(win.router).view == {}          # still usable on its own
        saved_views = []
        vdlg = SettingsDialog(win.router, surface=s, envelope=panel_ed,
                              on_change=lambda: saved_views.append(1))
        assert set(vdlg.view) == {"readout", "hints", "strong_flicker", "envelope_help"}
        assert not vdlg.view["strong_flicker"].isChecked(), "the stronger flicker comes switched off"
        metrics = s.fontMetrics()
        for height in (180, 217, 300, 620):
            s.resize(s.width(), height)
            first, *_, last = s._string_rows()
            readout_y, hint_y = s._text_lines(metrics, metrics)
            # A line that cannot fit its gap is left out; one that is drawn
            # never touches a string. With room, both are there.
            if readout_y is not None:
                assert readout_y + metrics.descent() <= first, \
                    f"at {height} px the readout would sit on the first string"
            if hint_y is not None:
                assert hint_y - metrics.ascent() >= last, \
                    f"at {height} px the hint would sit on the last string"
                assert hint_y + metrics.descent() <= height + 1
            if height >= 300:
                assert readout_y is not None and hint_y is not None
        for name in ("readout", "hints", "envelope_help"):
            vdlg.view[name].setChecked(False)
        assert not s.show_readout and not s.show_hints and not panel_ed.show_help
        assert len(saved_views) == 3 and s._text_lines(metrics, metrics) == (None, None)
        assert not s.grab().isNull() and not panel_ed.grab().isNull()   # paints bare
        for box in vdlg.view.values():
            box.setChecked(True)
        assert s.show_readout and s.show_hints and panel_ed.show_help and s.strong_flicker
        vdlg.view["strong_flicker"].setChecked(False)
        assert not s.strong_flicker

        # --- envelope editing: draw, move, reset, undo and redo -----------
        ed = win.envelope
        win.fxbar.lanes["reverb"].click()
        lane = win.engine.automation.lane("reverb")
        ed.reset_lane("reverb")
        ed.clear_history()
        w, h = ed.width(), ed.height()
        left, right = QtCore.Qt.LeftButton, QtCore.Qt.RightButton

        def press(fx, fy, b):
            ed.mousePressEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseButtonPress, QtCore.QPointF(fx * w, fy * h),
                b, b, QtCore.Qt.NoModifier))

        def drag(fx, fy, b):
            ed.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(fx * w, fy * h),
                QtCore.Qt.NoButton, b, QtCore.Qt.NoModifier))

        def release(fx, fy, b):
            ed.mouseReleaseEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseButtonRelease, QtCore.QPointF(fx * w, fy * h),
                b, QtCore.Qt.NoButton, QtCore.Qt.NoModifier))

        def same(a, b):
            return len(a) == len(b) and all(
                abs(p[0] - q[0]) < 1e-9 and abs(p[1] - q[1]) < 1e-9 for p, q in zip(a, b))

        def shape(points):                           # the curve without its height
            return [round(v - points[0][1], 9) for _t, v in points]

        # Left-drag draws a ramp.
        press(0.2, 0.8, left); drag(0.5, 0.5, left); drag(0.8, 0.3, left)
        release(0.8, 0.3, left)
        drawn = lane.points()
        assert len(drawn) == 3 and drawn[0][1] < drawn[-1][1]

        # Holding the right button and dragging moves the whole curve.
        press(0.5, 0.5, right)
        drag(0.5, 0.4, right)                        # up by a tenth of the height
        moved = lane.points()
        assert shape(moved) == shape(drawn)
        assert abs((moved[0][1] - drawn[0][1]) - 0.1) < 1e-9
        # Far past the top: it stops when its highest point meets the edge,
        # and the shape is untouched.
        drag(0.5, -6.0, right)
        top = lane.points()
        assert abs(max(v for _t, v in top) - 1.0) < 1e-9 and shape(top) == shape(drawn)
        drag(0.5, 9.0, right)                        # and likewise at the bottom
        bottom = lane.points()
        assert abs(min(v for _t, v in bottom)) < 1e-9 and shape(bottom) == shape(drawn)
        drag(0.5, 0.5, right)                        # back where the drag began
        assert same(lane.points(), drawn), "dragging back must give the same curve"
        drag(0.5, 0.4, right)
        release(0.5, 0.4, right)
        assert same(lane.points(), moved)

        # Undo steps back one whole gesture at a time, redo forward again.
        assert ed.undo() == "reverb" and same(lane.points(), drawn)
        assert ed.undo() == "reverb" and lane.points() == []
        assert ed.undo() is None
        assert ed.redo() == "reverb" and same(lane.points(), drawn)
        assert ed.redo() == "reverb" and same(lane.points(), moved)
        assert ed.redo() is None

        # A right-click that does not travel resets the lane to the bank's
        # default, and that too can be undone.
        win.engine.set_lane_rest("reverb", 0.9)      # as if the Amount slider had moved
        press(0.3, 0.3, right); drag(0.3, 0.3 + 1.0 / h, right)   # a 1-pixel wobble
        release(0.3, 0.3 + 1.0 / h, right)
        assert lane.points() == []
        assert lane.default == win.engine.lane_default("reverb") != 0.9
        assert ed.undo() == "reverb" and same(lane.points(), moved) and lane.default == 0.9
        assert ed.redo() == "reverb" and lane.points() == []

        # With nothing drawn, a right-drag moves the lane's resting value.
        rest = lane.default
        press(0.5, 0.5, right); drag(0.5, 0.3, right); release(0.5, 0.3, right)
        assert lane.points() == [] and abs(lane.default - (rest + 0.2)) < 1e-9
        win.engine._callback(out, 256, None, None)
        assert abs(win.engine.param_targets["reverb"] - (rest + 0.2)) < 1e-9
        assert ed.undo() == "reverb" and abs(lane.default - rest) < 1e-9

        # The window's shortcuts report what they did.
        win._on_redo()
        assert win.controls.status.full_text == "Redo: reverb envelope"
        win._on_undo()
        assert win.controls.status.full_text == "Undo: reverb envelope"

        # The real keys, typed with the play surface in focus: Ctrl+Shift+Z
        # and Ctrl+Y redo, Ctrl+Z undoes. (Skipped where the platform will not
        # make the window active, which shortcuts need.)
        from PySide6.QtTest import QTest
        win.activateWindow()
        win.surface.setFocus()
        for _ in range(5):
            qapp.processEvents()
        if QtWidgets.QApplication.activeWindow() is win:
            ctrl, shift = QtCore.Qt.ControlModifier, QtCore.Qt.ShiftModifier
            win.controls.status.setText("")
            QTest.keyClick(win.surface, QtCore.Qt.Key_Z, ctrl | shift)
            assert win.controls.status.full_text == "Redo: reverb envelope", \
                "Ctrl+Shift+Z did not reach the redo shortcut"
            QTest.keyClick(win.surface, QtCore.Qt.Key_Z, ctrl)
            assert win.controls.status.full_text == "Undo: reverb envelope", \
                "Ctrl+Z did not reach the undo shortcut"
            QTest.keyClick(win.surface, QtCore.Qt.Key_Y, ctrl)
            assert win.controls.status.full_text == "Redo: reverb envelope"
            QTest.keyClick(win.surface, QtCore.Qt.Key_Z, ctrl)
            print("  (real Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y key events checked)")
        else:
            print("  (window not active on this platform: shortcut keys not checked)")

        # Undo and redo while Play is on: the audio thread keeps sampling
        # the lane as it changes under it.
        win.fxbar.btnPlay.setChecked(True)
        undone = redone = 0
        while ed.undo() is not None:
            undone += 1
            win.engine._callback(out, 256, None, None)
        assert undone >= 3 and lane.points() == []
        while ed.redo() is not None:
            redone += 1
            win.engine._callback(out, 256, None, None)
        # at least everything just undone comes back (plus what was already
        # waiting to be redone)
        assert redone >= undone and np.all(np.isfinite(out))
        win.fxbar.btnPlay.setChecked(False)

        # The mouse wheel changes the loop's length: a second per notch, a
        # tenth with Ctrl. Time is added to or taken from the end; nothing
        # is stretched, and points past a shorter end are kept, not deleted.
        auto = win.engine.automation

        def wheel(notches, ctrl=False):
            ed.wheelEvent(QtGui.QWheelEvent(
                QtCore.QPointF(10, 10), QtCore.QPointF(10, 10), QtCore.QPoint(0, 0),
                QtCore.QPoint(0, int(notches * 120)), QtCore.Qt.NoButton,
                QtCore.Qt.ControlModifier if ctrl else QtCore.Qt.NoModifier,
                QtCore.Qt.NoScrollPhase, False))

        ed.reset_lane("reverb")
        auto.set_seconds(8.0)                        # whatever loop this synth comes with
        lane.set_points([(1.0, 0.2), (4.0, 0.5), (7.0, 0.9)])
        before = lane.points()
        wheel(+2)
        assert auto.seconds == 10.0 and lane.points() == before
        wheel(-1, ctrl=True)
        assert abs(auto.seconds - 9.9) < 1e-9
        wheel(-1, ctrl=True); wheel(-1, ctrl=True)   # 9.7, to check no drift builds up
        wheel(+3, ctrl=True)
        assert auto.seconds == 10.0
        wheel(-5)                                    # 5 s: the point at 7 s is out of reach
        assert auto.seconds == 5.0 and lane.points() == before
        assert lane.sample(4.0) == 0.5
        auto.playhead = 9.5                          # where it was on the long loop
        win.fxbar.btnPlay.setChecked(True)
        win.engine._callback(out, 256, None, None)
        assert 0.0 <= auto.playhead < auto.seconds, "the playhead must wrap into a shorter loop"
        win.fxbar.btnPlay.setChecked(False)
        # A whole-lane move counts the out-of-reach point too, so its shape
        # is not squashed while it is out of sight.
        press(0.5, 0.5, right); drag(0.5, -6.0, right); release(0.5, -6.0, right)
        raised = lane.points()
        assert abs(raised[-1][1] - 1.0) < 1e-9 and shape(raised) == shape(before)
        wheel(+3)                                    # back to 8 s: the same curve, complete
        assert auto.seconds == 8.0 and shape(lane.points()) == shape(before)
        wheel(-100)
        assert auto.seconds == auto.MIN_SECONDS
        wheel(+1000)
        assert auto.seconds == auto.MAX_SECONDS
        auto.set_seconds(8.0)
        # ...and the length travels with a session.
        from synthet import storage
        auto.set_seconds(12.0)
        saved = storage.session_dict(win.router, win.engine)
        auto.set_seconds(8.0)
        storage.apply_session(saved, win.router, win.engine)
        win.engine._callback(out, 256, None, None)   # the lanes land with the bank
        assert auto.seconds == 12.0
        auto.set_seconds(8.0)

        # Each synth keeps its own envelopes. Picking another synth shows that
        # synth's lanes, and coming back shows these again; the undo list is
        # emptied on the way, since its steps were about the other lanes.
        win.fxbar.lanes["gain"].click()
        gain = win.engine.automation.lane("gain")
        ed.reset_lane("gain")
        press(0.1, 0.7, left); drag(0.6, 0.2, left); release(0.6, 0.2, left)
        mine = gain.points()
        assert len(mine) == 2 and win.engine.synth_name == "bitstring"
        pick_synth("modulokoto")
        assert gain.points() == [], "the koto has its own (undrawn) gain lane"
        assert ed.undo() is None, "undo must not reach into another synth's lanes"
        press(0.2, 0.5, left); release(0.2, 0.5, left)       # draw a point on the koto
        koto_points = gain.points()
        pick_synth("bitstring")
        assert same(gain.points(), mine)
        pick_synth("modulokoto")
        assert same(gain.points(), koto_points)
        ed.reset_lane("gain")
        pick_synth("bitstring")
        # Right-click puts a lane back to the synth's built-in curve, when it
        # comes with one, not just to flat.
        BitStringSynth.DEFAULT_CURVES = {"gain": [(0.0, 0.3), (4.0, 0.6)]}
        try:
            press(0.3, 0.3, right); release(0.3, 0.3, right)
            assert gain.points() == [(0.0, 0.3), (4.0, 0.6)]
            assert gain.default == BitStringSynth.DEFAULTS["gain"]
        finally:
            del BitStringSynth.DEFAULT_CURVES
        ed.reset_lane("gain")
        assert gain.points() == []

        ed.clear_history()                           # as a session load does
        assert ed.undo() is None and ed.redo() is None
        ed.reset_lane("reverb")
        ed.clear_history()
        win.fxbar.lanes["gain"].click()

        win.close()
    finally:
        sd.OutputStream = orig


def test_wrapped_bars_leave_the_instrument_playable():
    from PySide6 import QtWidgets
    from synthet import app as app_module
    from synthet.input_router import MODE_LABELS, Mode

    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = None
    try:
        win = app_module.Main()
        win.show()
        qapp.processEvents()
        minimum = win.minimumSize()
        assert minimum.width() >= 498 and minimum.height() >= 376
        assert [win.controls.mode.itemData(i) for i in range(win.controls.mode.count())] == [
            mode.name for mode in Mode]
        assert win.controls.mode.currentText() == MODE_LABELS[Mode.MOUSE_STRUM]
        assert win.controls.mode.itemText(2).endswith("(experimental)")
        assert win.controls.btnLoad.toolTip() == "Load a saved session, or play a MIDI file or a demo"

        outer = win.centralWidget()
        margins = outer.layout().contentsMargins()
        gutter = margins.left() + margins.right()
        widths = {minimum.width(), 1336, 1600}
        for bar in (win.controls, win.fxbar):
            previous = len(bar.wrap.rows(minimum.width() - gutter))
            for width in range(minimum.width() + 1, 1601):
                rows = len(bar.wrap.rows(width - gutter))
                if rows != previous:
                    widths.update((width - 1, width))
                    previous = rows

        for width in sorted(widths):
            win.resize(width, minimum.height())
            qapp.processEvents()
            panes = (win.controls, win.surface, win.fxbar, win.envelope)
            for above, below in zip(panes, panes[1:]):
                assert above.geometry().bottom() < below.geometry().top(), (width, above, below)
            assert all(outer.rect().contains(pane.geometry()) for pane in panes), width
            for bar in (win.controls, win.fxbar):
                for i in range(bar.wrap.count()):
                    group = bar.wrap.itemAt(i).widget()
                    assert bar.rect().contains(group.geometry()), (width, group.geometry())
            rows = win.surface._string_rows()
            assert win.surface.height() >= 150 and rows[0] >= 26
            assert rows == sorted(set(rows))

        win.resize(minimum)
        qapp.processEvents()
        output, status = win.controls.output, win.controls.status
        labels = (output, status)
        output.setText("Sound: Speakers (Desktop Audio Output, Device 1)")
        status.setText("Undo: gain envelope")
        compact_widths = tuple(label.width() for label in labels)
        spare = sum(label.maximumWidth() - label.minimumWidth() for label in labels)
        win.resize(win.controls.wrap.sizeHint().width() + spare + gutter, 620)
        qapp.processEvents()
        assert all(label.width() == label.maximumWidth() for label in labels)
        assert any(label.width() > width for label, width in zip(labels, compact_widths))
        win.resize(minimum)
        qapp.processEvents()
        assert tuple(label.width() for label in labels) == compact_widths
        assert output.toolTip() == output.full_text
        for start in (win.start_first_steps, win.start_demo):
            start()
            win.surface.grab()
            hit = win.surface._skip_rect
            assert hit and win.surface.rect().contains(hit)
            assert hit.bottom() < win.surface._string_rows()[0]
            win.surface.guide.skip()
        assert win.start_demo({"name": "Last string", "steps": [["click", 5], ["wait", 2]]})
        win.surface._tick()
        image = win.surface.grab().toImage()
        last = win.surface._string_rows()[-1]
        x = int(0.62 * win.surface.width())
        for y in range(last + 1, min(image.height(), last + 10)):
            for col in range(x - 28, x + 29):
                pixel = image.pixelColor(col, y)
                assert not (pixel.red() > 220 and pixel.green() > 180 and pixel.blue() < 180)
        win.surface.guide.skip()
    finally:
        if win is not None:
            win.close()
        sd.OutputStream = orig


def test_takes_and_sessions_are_not_lost():
    """Recordings and sessions survive the ways they could be lost: two takes
    in one second, closing while recording, a save that fails."""
    import os
    import tempfile
    import soundfile as sf

    class Stream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    orig = sd.OutputStream
    sd.OutputStream = Stream
    from PySide6 import QtWidgets
    from synthet import app as app_module
    real_new_path = app_module._new_take_path
    folder = tempfile.mkdtemp()
    fixed = os.path.join(folder, "take-20260101-120000.wav")
    app_module._new_take_path = lambda: fixed            # the clock stands still
    try:
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        out = np.zeros((256, 2), dtype=np.float32)

        def record(win, blocks):
            win._on_record(True)
            win.engine.pluck(0, 1.0)
            for _ in range(blocks):
                win.engine._callback(out, 256, None, None)

        win = app_module.Main()
        # Two takes stopped in the same second do not share a file.
        record(win, 4); win._on_record(False)
        record(win, 7); win._on_record(False)
        second = os.path.join(folder, "take-20260101-120000-2.wav")
        assert sf.info(fixed).frames == 4 * 256, "the first take was overwritten"
        assert sf.info(second).frames == 7 * 256
        assert win.controls.status.full_text == f"Saved {second}"
        win._on_record(True); win._on_record(False)        # nothing recorded
        assert set(os.listdir(folder)) == {os.path.basename(fixed), os.path.basename(second)}, \
            f"an empty recording must not leave a file: {os.listdir(folder)}"

        # A take whose save failed and was cancelled can be saved by trying again:
        # pressing Rec offers to save it before a new take replaces it.
        asked = []
        target = folder                                    # a folder: cannot be written
        app_module._new_take_path = lambda: target
        win._ask_take_path = lambda path, exc: asked.append(path) or ""
        record(win, 5); win._on_record(False)
        assert win.engine.has_take() and asked == [folder]
        rescued = os.path.join(folder, "rescued.wav")
        win._ask_take_path = lambda path, exc: rescued
        record(win, 2)                                     # Rec again: the old take first
        assert sf.info(rescued).frames == 5 * 256, "the unsaved take was dropped"
        app_module._new_take_path = lambda: os.path.join(folder, "closing.wav")
        # Closing the window while recording saves the take.
        win.close()
        assert sf.info(os.path.join(folder, "closing.wav")).frames == 2 * 256
        assert not win.engine.has_take()

        # A session save that fails says so and leaves the file alone; a load
        # of a broken file says so and changes nothing.
        win = app_module.Main()
        warned = []
        win._warn = lambda title, text: warned.append(title)
        session = os.path.join(folder, "s.json")
        with open(session, "w", encoding="utf-8") as f:
            f.write('{"synth": "strings"}')
        real_save = app_module.storage.save_session

        def failing(path, data):
            raise OSError("disk full")

        app_module.storage.save_session = failing
        try:
            win._save_session_to(session)
        finally:
            app_module.storage.save_session = real_save
        assert warned == ["Could not save the session"]
        assert open(session, encoding="utf-8").read() == '{"synth": "strings"}'
        broken = os.path.join(folder, "broken.json")
        with open(broken, "w", encoding="utf-8") as f:
            f.write("{ this is not json")
        before = (win.engine.synth_name, win.router.mode)
        win._load_session_from(broken)
        assert warned[-1] == "Could not load the session"
        assert (win.engine.synth_name, win.router.mode) == before
        # A file that is JSON but not a session: the same, and nothing changes.
        with open(broken, "w", encoding="utf-8") as f:
            f.write("[1, 2, 3]")
        assert win._load_session_from(broken) is False and len(warned) == 3
        assert (win.engine.synth_name, win.router.mode) == before
        # A session with one unusable part loads without that part (it used
        # to stop half-way, with the buttons showing the synth it had left).
        partial = os.path.join(folder, "partial.json")
        with open(partial, "w", encoding="utf-8") as f:
            f.write('{"mode": "MOUSE_PITCH", "synth": "strings", "fx": null}')
        assert win.engine.synth_name == "modulokoto"
        assert win._load_session_from(partial) is True and len(warned) == 3
        assert win.engine.synth_name == "strings" == win.controls.synth_name()
        assert win.router.mode.name == "MOUSE_PITCH"
        win.close()
    finally:
        sd.OutputStream = orig
        app_module._new_take_path = real_new_path


def test_strings_pluck_where_they_are_drawn():
    """A string plucks when the pointer arrives on the line that is drawn,
    from above or below, anywhere along it; and nothing plucks where no
    string is drawn, whichever device is strumming."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from synthet.audio_engine import AudioEngine
        from synthet.input_router import InputRouter
        from synthet.surfaces import PerformanceSurface
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        engine = AudioEngine(n_strings=6)
        router = InputRouter(engine, n_strings=6)
        plucked = []
        engine.pluck = lambda string, velocity=1.0, **kw: plucked.append(string)

        class Pen:                       # a tablet event, as far as the surface looks at it
            def __init__(self, x, y, kind=QtCore.QEvent.TabletMove):
                self._at, self._kind = QtCore.QPointF(x, y), kind
            def position(self): return self._at
            def pressure(self): return 0.5
            def type(self): return self._kind
            def accept(self): pass

        for width, height in ((600, 200), (640, 333), (946, 187), (1280, 401)):
            size = f"{width}x{height}"
            s = PerformanceSurface(router, n_strings=6)
            s.resize(width, height)
            s.rest_strips = False
            s.show_readout = s.show_hints = False        # strings only, for the pixel checks
            rows = s._string_rows()
            assert rows == sorted(set(rows)) and 0 < rows[0] and rows[-1] < height

            def move(x, y):
                s.mouseMoveEvent(QtGui.QMouseEvent(
                    QtCore.QEvent.MouseMove, QtCore.QPointF(x, y),
                    QtCore.Qt.NoButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier))

            def fresh():
                router.pointer_released("mouse")
                s._last["mouse"] = None
                plucked.clear()

            image = s.grab().toImage()

            def lit(x, y):
                return image.pixelColor(x, y).red() > 50
            for i, row in enumerate(rows):
                # Drawn on this row and no other, from edge to edge.
                for x in (0, 2, width // 2, width - 1):
                    assert lit(x, row), f"{size}: string {i} is not drawn at x={x}"
                assert not lit(width // 2, row - 1) and not lit(width // 2, row + 1), size
                # Arriving on the row plucks, from either side, wherever along it.
                for x in (2, width // 2, width - 3):
                    for start, before, beyond in ((row - 3, row - 1, row + 1),
                                                  (row + 3, row + 1, row - 1)):
                        fresh()
                        move(x, start); move(x, before)
                        assert plucked == [], f"{size}: string {i} plucked before its line"
                        move(x, row)
                        assert plucked == [i], f"{size}: arriving on string {i} did not pluck it"
                        move(x, beyond)
                        assert plucked == [i], f"{size}: leaving string {i} plucked it again"

            # With rest strips the strings stop at the strips, for the pen too
            # when the pen is strumming (in MOUSE_STRUM both devices strum).
            s.rest_strips = True
            lo, hi = s._strings_span()
            assert 0 < lo < hi < width
            image = s.grab().toImage()
            assert lit((lo + hi) // 2, rows[2]) and not lit(lo - 20, rows[2])
            for x in (2, width - 3):
                plucked.clear()
                s.tabletEvent(Pen(x, 1)); s.tabletEvent(Pen(x, height - 1))
                s.tabletEvent(Pen(x, height - 1, QtCore.QEvent.TabletRelease))
                assert plucked == [], f"{size}: the pen plucked inside a rest strip"
            s.tabletEvent(Pen(lo + 40, 1)); s.tabletEvent(Pen(lo + 40, height - 1))
            s.tabletEvent(Pen(lo + 40, height - 1, QtCore.QEvent.TabletRelease))
            assert plucked == [0, 1, 2, 3, 4, 5]
            # In DUAL_ANALOG the pen bends instead, and the whole width is its.
            router.set_mode("DUAL_ANALOG")
            assert s.rest_width() > 0
            s.tabletEvent(Pen(2, height // 2))
            assert router.current_bend < -0.45 * router.pitch_range
            router.set_mode("MOUSE_STRUM")
            router.reset_pitch()
            s.timer.stop()
    finally:
        sd.OutputStream = orig


def test_markers_and_gestures_mean_what_they_show():
    """The pitch readout shows the bend that is sounding (not where the
    cursor happens to be), and a right-drag across the envelope editor is
    not a right-click."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from synthet.audio_engine import AudioEngine
        from synthet.input_router import InputRouter
        from synthet.surfaces import EnvelopeEditor, PerformanceSurface
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        engine = AudioEngine(n_strings=6)
        router = InputRouter(engine, n_strings=6)
        left, right, none = QtCore.Qt.LeftButton, QtCore.Qt.RightButton, QtCore.Qt.NoButton

        def send(widget, kind, x, y, button, held):
            handler = {QtCore.QEvent.MouseButtonPress: widget.mousePressEvent,
                       QtCore.QEvent.MouseMove: widget.mouseMoveEvent,
                       QtCore.QEvent.MouseButtonRelease: widget.mouseReleaseEvent}[kind]
            handler(QtGui.QMouseEvent(kind, QtCore.QPointF(x, y), button, held,
                                      QtCore.Qt.NoModifier))

        press, move, release = (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseMove,
                                QtCore.QEvent.MouseButtonRelease)

        # --- the pitch marker --------------------------------------------
        s = PerformanceSurface(router, n_strings=6)
        s.resize(600, 300)
        router.set_mode("MOUSE_PITCH")
        assert router.pitch_range == 24.0
        send(s, press, 525, 150, left, left)             # 7/8 of the way across: +9
        assert router.current_bend == 9.0
        assert s.pitch_readout().startswith("+9.0 st") and s.pitch_marks() == (9.0, 9.0)
        send(s, release, 525, 150, left, none)
        send(s, press, 525, 150, right, right)           # right-click: back to zero
        send(s, release, 525, 150, right, none)
        assert router.current_bend == 0.0
        assert s.pitch_readout().startswith("+0.0 st"), \
            f"the bend is zero but the surface says {s.pitch_readout()!r}"
        sounding, cursor = s.pitch_marks()
        assert sounding == 0.0 and cursor == 9.0         # the cursor has not moved
        send(s, move, 100, 150, none, none)              # hovering changes nothing you hear
        assert router.current_bend == 0.0 and s.pitch_readout().startswith("+0.0 st")
        sounding, cursor = s.pitch_marks()
        assert sounding == 0.0 and abs(cursor - (100 / 600 - 0.5) * 24.0) < 1e-9
        assert not s.grab().isNull()
        # A chord key takes the bend off, and the router's own note of it follows.
        send(s, press, 525, 150, left, left)
        send(s, release, 525, 150, left, none)
        assert router.current_bend == 9.0
        router.do("root_1")
        assert router.current_bend == 0.0
        s.timer.stop()

        # --- right-drag in the envelope editor -----------------------------
        ed = EnvelopeEditor(engine)
        ed.resize(600, 200)
        lane = engine.automation.lane("gain")
        curve = [(1.0, 0.25), (5.0, 0.75)]
        lane.set_points(curve)
        send(ed, press, 100, 100, right, right)
        for x in range(110, 230, 10):                    # sideways, a pixel of wobble
            send(ed, move, x, 101, none, right)
        send(ed, release, 220, 101, right, none)
        assert lane.points() == curve, "a sideways right-drag reset the lane"
        assert ed.undo() is None, "and nothing was done, so there is nothing to undo"
        # A right-click that stays put still resets...
        send(ed, press, 100, 100, right, right)
        send(ed, move, 101, 101, none, right)
        send(ed, release, 101, 101, right, none)
        assert lane.points() == []
        assert ed.undo() == "gain" and lane.points() == curve
        # ...and an up-and-down right-drag still moves the curve.
        send(ed, press, 100, 100, right, right)
        send(ed, move, 100, 80, none, right)
        send(ed, release, 100, 80, right, none)
        assert [round(v, 9) for _t, v in lane.points()] == [0.35, 0.85]
        ed.timer.stop()
    finally:
        sd.OutputStream = orig


def test_keys_always_reach_the_instrument():
    """The keyboard plays the instrument, so nothing else in the window may
    take it: not a button that was clicked, not the mode list, not Tab, not
    the FX panel. And what MIDI asks for is done on the GUI thread."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        import threading
        from PySide6 import QtWidgets, QtCore, QtGui
        from PySide6.QtTest import QTest
        from synthet import app as app_module, keymap as km
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = app_module.Main()
        win.show()
        for _ in range(5):
            qapp.processEvents()
        plucked = []
        win.engine.pluck = lambda string, velocity=1.0, **kw: plucked.append(string)

        # Nothing in the two bars can take the keyboard.
        for bar in (win.controls, win.fxbar):
            for kind in (QtWidgets.QAbstractButton, QtWidgets.QComboBox,
                         QtWidgets.QAbstractSlider):
                for control in bar.findChildren(kind):
                    assert control.focusPolicy() == QtCore.Qt.NoFocus, \
                        f"{type(control).__name__} {getattr(control, 'text', str)()!r} takes the keyboard"
        win.surface.setFocus()
        for control in (win.controls.btnMute, win.controls.btnMute, win.controls.snap,
                        win.controls.snap, win.fxbar.btnPlay, win.fxbar.btnPlay):
            QTest.mouseClick(control, QtCore.Qt.LeftButton)
            assert win.focusWidget() is win.surface, f"{control.text()} took the keyboard"
        assert not win.engine.muted

        # Pick a mode from the list, the way a player does (click it, choose,
        # the list closes), and that mode's keys play at once.
        combo = win.controls.mode

        def pick_mode(name):
            QTest.mouseClick(combo, QtCore.Qt.LeftButton)      # the list drops down
            qapp.processEvents()
            view = combo.view()
            assert view.isVisible(), "the mode list did not open"
            view.setCurrentIndex(combo.model().index(combo.findData(name), 0))
            QTest.keyClick(view, QtCore.Qt.Key_Return)         # choose; the list closes
            qapp.processEvents()
            assert not view.isVisible() and win.router.mode.name == name

        pick_mode("MOUSE_PITCH")
        assert win.focusWidget() is win.surface, "the mode list kept the keyboard"
        QTest.keyClick(win.focusWidget(), QtCore.Qt.Key_1)
        assert plucked == [0]
        # The same steps with the list allowed to take the keyboard, as it
        # was before, do lose it: so the check above can tell the difference.
        combo.setFocusPolicy(QtCore.Qt.StrongFocus)
        pick_mode("MOUSE_STRUM"); pick_mode("MOUSE_PITCH")
        assert win.focusWidget() is combo
        QTest.keyClick(win.focusWidget(), QtCore.Qt.Key_1)
        assert plucked == [0], "with the keyboard on the list, 1 should not have plucked"
        combo.setFocusPolicy(QtCore.Qt.NoFocus)
        win.surface.setFocus()
        assert win.router.mode.name == "MOUSE_PITCH"
        # 7 strums all the strings, here and in every mode.
        for name in ("MOUSE_STRUM", "DUAL_ANALOG", "MOUSE_PITCH"):
            win.router.set_mode(name)
            plucked.clear()
            QTest.keyClick(win.focusWidget(), QtCore.Qt.Key_7)
            assert plucked == [0, 1, 2, 3, 4, 5] and not win.engine.muted, name
        # Space chokes, in every mode. It does not press the button that was
        # clicked last (Mute, above), and a tap of it does not mute.
        from synthet.surfaces import MUTE_HOLD_SECONDS
        s, hold = win.surface, win.surface._mute_hold
        choked, snarled = [], []
        win.engine.damp_all = lambda: choked.append(win.router.mode.name)
        win.engine.snarl = lambda on: snarled.append(on)
        for name in ("MOUSE_PITCH", "MOUSE_STRUM", "DUAL_ANALOG"):
            win.router.set_mode(name)
            plucked.clear()
            QTest.keyClick(s, QtCore.Qt.Key_Space)
            assert plucked == [], f"Space plucked in {name}"
        assert choked == ["MOUSE_PITCH", "MOUSE_STRUM", "DUAL_ANALOG"]
        assert not hold.isActive() and not win.engine.muted
        # Held down, it mutes as Esc does at once: the choke first, then,
        # with the key still down when the time is up, the kill switch.
        assert abs(hold.interval() - MUTE_HOLD_SECONDS * 1000) < 1 and hold.isSingleShot()
        QTest.keyPress(s, QtCore.Qt.Key_Space)
        assert len(choked) == 4 and hold.isActive() and not win.engine.muted
        hold.timeout.emit()                              # the time is up
        assert win.engine.muted and win.controls.btnMute.isChecked()
        QTest.keyRelease(s, QtCore.Qt.Key_Space)
        assert win.engine.muted and not hold.isActive(), "letting go lifted the mute"
        # Muted, a press of the same key unmutes, at once. It starts no
        # hold, so keeping it down does not mute again; pressed after that,
        # it is the choke once more.
        before = len(choked)
        QTest.keyPress(s, QtCore.Qt.Key_Space)
        assert not win.engine.muted and not win.controls.btnMute.isChecked()
        assert not hold.isActive(), "the press that unmutes started a hold"
        QTest.keyRelease(s, QtCore.Qt.Key_Space)
        assert not win.engine.muted
        QTest.keyClick(s, QtCore.Qt.Key_Space)
        assert len(choked) == before + 2 and not win.engine.muted and not hold.isActive()
        assert "Space" in win.controls.status.full_text or win.controls.status.full_text == ""
        win.controls.btnMute.toggle()                    # Esc and the button still do both
        assert win.engine.muted and "Space" in win.controls.status.full_text
        win.controls.btnMute.toggle()
        assert not win.engine.muted
        # Let go in time, or with the keyboard gone elsewhere, it does not.
        QTest.keyPress(s, QtCore.Qt.Key_Space)
        s.focusOutEvent(QtGui.QFocusEvent(QtCore.QEvent.FocusOut))
        assert not hold.isActive() and not win.engine.muted
        QTest.keyRelease(s, QtCore.Qt.Key_Space)
        # The snarl key snarls for as long as it is down, in every mode, and
        # is let go of if the keyboard goes elsewhere while it is down.
        for name in ("DUAL_ANALOG", "MOUSE_STRUM", "MOUSE_PITCH"):
            win.router.set_mode(name)
            del snarled[:]
            QTest.keyPress(s, QtCore.Qt.Key_QuoteLeft)
            assert snarled == [True], (name, snarled)
            QTest.keyRelease(s, QtCore.Qt.Key_QuoteLeft)
            assert snarled == [True, False], (name, snarled)
        QTest.keyPress(s, QtCore.Qt.Key_QuoteLeft)
        s.focusOutEvent(QtGui.QFocusEvent(QtCore.QEvent.FocusOut))
        assert snarled == [True, False, True, False]
        QTest.keyRelease(s, QtCore.Qt.Key_QuoteLeft)
        assert snarled == [True, False, True, False], "let go of twice"
        # Shift, held: only the snarl key snarls. The engine is told when
        # Shift goes down and comes up, and from the mouse too (it may have
        # gone down while another window had the keyboard).
        by_hand = []
        win.engine.snarl_by_hand = lambda on: by_hand.append(on)
        shift = QtCore.Qt.ShiftModifier
        QTest.keyPress(s, QtCore.Qt.Key_Shift)
        assert by_hand == [True] and win.router.snarl_is_by_hand
        QTest.keyRelease(s, QtCore.Qt.Key_Shift)
        assert by_hand == [True, False] and not win.router.snarl_is_by_hand
        # With it down the keys play as they do without it, though they type
        # something else: ~ is the snarl key, ! plucks string 1, Space chokes.
        # (QTest presses Shift itself before a key sent with it, and lets go
        # of it after: so Shift goes down and up around each of these.)
        del snarled[:], choked[:], by_hand[:]
        plucked.clear()
        QTest.keyPress(s, QtCore.Qt.Key_AsciiTilde, shift)
        assert by_hand == [True] and snarled == [True], "Shift and the snarl key did not snarl"
        QTest.keyRelease(s, QtCore.Qt.Key_AsciiTilde, shift)
        assert snarled == [True, False] and by_hand == [True, False]
        QTest.keyClick(s, QtCore.Qt.Key_Exclam, shift)
        QTest.keyClick(s, QtCore.Qt.Key_Ampersand, shift)          # 7: all six
        assert plucked == [0, 0, 1, 2, 3, 4, 5], plucked
        QTest.keyClick(s, QtCore.Qt.Key_Space, shift)
        assert len(choked) == 1 and not hold.isActive()
        assert by_hand == [True, False] * 4
        # A key whose Shift character has a job of its own keeps that job.
        win.router.keymap.bind("pluck_2", "!")
        plucked.clear()
        QTest.keyClick(s, QtCore.Qt.Key_Exclam, shift)
        assert plucked == [1]
        win.router.keymap.reset()
        # The strings panel shows it: with Shift down the background and the
        # strings change colour (eased in over a few frames), and go back.
        def colours():
            picture = s.grab().toImage()
            row = s._string_rows()[2]
            return (picture.pixelColor(s.width() // 2, row - 10).getRgb()[:3],
                    picture.pixelColor(s.width() // 2, row).getRgb()[:3])

        s.rest_strips = False
        win.router.set_mode("MOUSE_STRUM")       # no pitch grid under the sample points
        for _ in range(60):                      # the glow of the plucks above dies away
            s._tick()
        plain = colours()
        QTest.keyPress(s, QtCore.Qt.Key_Shift)
        for _ in range(40):
            s._tick()
        held_colours = colours()
        assert held_colours[0] != plain[0], "the background does not show Shift"
        assert held_colours[1] != plain[1], "the strings do not show Shift"
        QTest.keyRelease(s, QtCore.Qt.Key_Shift)
        for _ in range(40):
            s._tick()
        assert colours() == plain, "the panel did not go back when Shift came up"
        # A snarl shows too, whatever started it: the panel changes colour,
        # steadily, and the ringing strings take turns being lit, a few
        # turns a second (on the wire it is 1500), the others dimmed.
        import synthet.surfaces as surfaces_module
        from synthet.surfaces import SNARL_TURNS_SHOWN
        assert 2 <= SNARL_TURNS_SHOWN <= 20, "slow enough to see, and to be easy on the eyes"

        class Clock:
            now = 100.0
            def perf_counter(self): return self.now

        real_time, clock = surfaces_module.time, Clock()
        surfaces_module.time = clock
        try:
            win.engine.snarl_depth, win.engine.ringing = 1.0, 0b010100    # strings 2 and 4
            for _ in range(40):
                s._tick()
            rows = s._string_rows()
            x = s.width() // 2

            def look():
                picture = s.grab().toImage()
                return [picture.pixelColor(x, rows[i]).getRgb()[:3] for i in range(6)] + [
                    picture.pixelColor(x, rows[0] - 10).getRgb()[:3]]

            first = look()
            assert first[6] != plain[0], "the background does not show the snarl"
            assert first[6] != held_colours[0], "the snarl looks like Shift"
            lit, dim = sorted((first[2], first[4]), key=sum, reverse=True)
            assert sum(lit) > sum(first[0]) > sum(dim), \
                f"one ringing string lit, the other dimmed, the rest as usual: {first[:6]}"
            assert first[0] == first[1] == first[3] == first[5], "a silent string joined in"
            clock.now += 1.0 / SNARL_TURNS_SHOWN         # the next turn
            second = look()
            assert (second[2], second[4]) == (first[4], first[2]), "the turn did not pass on"
            assert second[6] == first[6], "the background changed with every turn"
            # The panel pulses too, slowly, between two dark reds that are
            # close together; "Stronger snarl flicker" in Settings widens
            # the gap. Both stay inside the usual limits for flashing light
            # (WCAG 2.3.1): no more than three flashes a second, and a flash
            # only counts from a tenth of full brightness, or a saturated red.
            from synthet.surfaces import SNARL_PULSE_TURNS, SNARL_REDS
            from synthet.settings import SettingsDialog

            def brightness(colour):                  # WCAG relative luminance
                def linear(c):
                    c /= 255.0
                    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
                red, green, blue = (linear(c) for c in colour)
                return 0.2126 * red + 0.7152 * green + 0.0722 * blue

            flashes_a_second = SNARL_TURNS_SHOWN / SNARL_PULSE_TURNS / 2.0
            assert flashes_a_second <= 3.0, f"the panel would flash {flashes_a_second} times a second"
            for strong, (one, two) in SNARL_REDS.items():
                assert abs(brightness(one) - brightness(two)) < 0.02, (strong, one, two)
                for colour in (one, two):
                    assert colour[0] / sum(colour) < 0.8, f"{colour} is a saturated red"
            gap = {strong: abs(brightness(a) - brightness(b)) for strong, (a, b) in SNARL_REDS.items()}
            assert gap[True] > gap[False] > 0, "the stronger setting is not stronger"
            assert not s.strong_flicker, "the stronger flicker is for the player to switch on"
            clock.now = 100.0
            calm = [look()[6]]
            clock.now += SNARL_PULSE_TURNS / SNARL_TURNS_SHOWN       # half a pulse on
            calm.append(look()[6])
            assert tuple(calm) == SNARL_REDS[False], calm
            dialog = SettingsDialog(win.router, surface=s)
            dialog.view["strong_flicker"].setChecked(True)
            assert s.strong_flicker
            assert look()[6] == SNARL_REDS[True][1]
            dialog.view["strong_flicker"].setChecked(False)
            assert not s.strong_flicker and look()[6] == SNARL_REDS[False][1]
            clock.now = 100.0
            # One string alone takes no turns; and with the snarl over the
            # panel is as it was.
            win.engine.ringing = 0b000100
            s._tick()
            assert look()[2] == first[0]
            win.engine.snarl_depth, win.engine.ringing = 0.0, 0
            for _ in range(40):
                s._tick()
            assert colours() == plain, "the panel did not go back after the snarl"
        finally:
            surfaces_module.time = real_time
        s.rest_strips = None
        win.router.set_mode("MOUSE_PITCH")
        del by_hand[:]
        # From the mouse, and let go of when the keyboard goes elsewhere.
        del by_hand[:]
        at = QtCore.QPointF(5, 5)
        s.mouseMoveEvent(QtGui.QMouseEvent(QtCore.QEvent.MouseMove, at, at, QtCore.Qt.NoButton,
                                           QtCore.Qt.NoButton, shift))
        assert by_hand == [True]
        s.focusOutEvent(QtGui.QFocusEvent(QtCore.QEvent.FocusOut))
        assert by_hand == [True, False]
        s.mouseMoveEvent(QtGui.QMouseEvent(QtCore.QEvent.MouseMove, at, at, QtCore.Qt.NoButton,
                                           QtCore.Qt.NoButton, QtCore.Qt.NoModifier))
        assert by_hand == [True, False]
        from synthet import keymap as keys_table
        assert any("Shift" in key for key, _what in keys_table.FIXED_KEYS)
        # Alt, held: a chord key bends the ringing strings into the chord.
        # Without it they ring out and change when next plucked.
        assert any("Alt" in key for key, _what in keys_table.FIXED_KEYS)
        # The list of controls has to fit its window, and its descriptions
        # are not wrapped: one of a hundred characters made the list scroll
        # sideways. (Counted in characters, since fonts differ by machine;
        # with the app's own font the longest of these is 362 px in a list
        # 557 px wide.)
        for _key, what in keys_table.FIXED_KEYS:
            assert len(what) <= 60, f"too long for the Controls window: {what!r}"
        for _action, label, _context, _default in keys_table.ACTIONS:
            assert len(label) <= 48, f"too long for the Controls window: {label!r}"
        fretted = []
        win.engine.set_chord = lambda root, quality="maj", ring_out=False: fretted.append(ring_out)
        win.router.set_mode("MOUSE_STRUM")
        QTest.keyClick(s, QtCore.Qt.Key_A)
        QTest.keyClick(s, QtCore.Qt.Key_W)                       # a chord type, too
        assert fretted == [True, True] and not win.router.bend_into
        QTest.keyPress(s, QtCore.Qt.Key_Alt)
        assert win.router.bend_into
        QTest.keyRelease(s, QtCore.Qt.Key_Alt)
        assert not win.router.bend_into
        QTest.keyClick(s, QtCore.Qt.Key_S, QtCore.Qt.AltModifier)    # QTest holds Alt for it
        assert fretted == [True, True, False] and not win.router.bend_into
        QTest.keyPress(s, QtCore.Qt.Key_Alt)
        s.focusOutEvent(QtGui.QFocusEvent(QtCore.QEvent.FocusOut))
        assert not win.router.bend_into, "Alt stayed down when the keyboard went elsewhere"
        QTest.keyRelease(s, QtCore.Qt.Key_Alt)
        del win.engine.set_chord
        win.router.set_mode("MOUSE_PITCH")
        del win.engine.damp_all, win.engine.snarl, win.engine.snarl_by_hand
        plucked.clear()
        assert win.router.mode.name == "MOUSE_PITCH"
        # Tab is not a key to play with, and does not move the keyboard away.
        assert not km.can_bind("Tab") and not km.can_bind("Backtab")
        QTest.keyClick(win.surface, QtCore.Qt.Key_Tab)
        assert win.focusWidget() is win.surface

        # In the FX panel Esc is still the kill switch (it used to close the
        # panel and leave the sound on), and undo still undoes.
        win._on_fx()
        panel = win.fx_panel

        def key(k, mods=QtCore.Qt.NoModifier):
            panel.keyPressEvent(QtGui.QKeyEvent(QtCore.QEvent.KeyPress, k, mods))

        key(QtCore.Qt.Key_Escape)
        assert win.engine.muted and panel.isVisible()
        key(QtCore.Qt.Key_Escape)
        assert not win.engine.muted and panel.isVisible()
        lane = win.engine.automation.lane(win.envelope.active_lane)
        before = lane.points()
        win.envelope._remember(win.envelope.active_lane)
        lane.set_points([(1.0, 0.5)])
        key(QtCore.Qt.Key_Z, QtCore.Qt.ControlModifier)
        assert lane.points() == before
        plucked.clear()
        key(QtCore.Qt.Key_2)                              # and the playing keys still play
        assert plucked == [1]
        panel.close()

        # MIDI arrives on its own thread; the mode change it asks for (which
        # redraws the mode list) is carried out on the GUI thread.
        where = []
        win.router.on_mode_change = lambda mode: (
            where.append(threading.current_thread() is threading.main_thread()),
            win._on_mode_change(mode))

        class Msg:
            type = "note_on"; note = 2; velocity = 100

        win.set_midi_plays(False)                         # notes switch the mode
        worker = threading.Thread(target=lambda: win.midi.on_message(Msg()))
        worker.start(); worker.join()
        assert where == [], "the MIDI thread changed the mode itself"
        for _ in range(5):
            qapp.processEvents()
        assert where == [True] and win.router.mode.name == "DUAL_ANALOG"
        assert win.controls.mode.currentData() == "DUAL_ANALOG"
        # A note that plays takes the same road: nothing reaches the engine
        # from the MIDI thread itself.
        win.set_midi_plays(True)
        played = []
        win.engine.play_note = lambda *a, **k: played.append(
            threading.current_thread() is threading.main_thread())
        worker = threading.Thread(target=lambda: win.midi.on_message(Msg()))
        worker.start(); worker.join()
        assert played == [], "the MIDI thread played the note itself"
        for _ in range(5):
            qapp.processEvents()
        assert played == [True] and win.router.mode.name == "DUAL_ANALOG"
        del win.engine.play_note
        win.midi_notes.release_all()

        # A block the audio thread could not make costs that block only, so
        # nothing would be heard of it: the status line says it happened.
        win._check_audio()
        assert "Audio error" not in win.controls.status.full_text
        win.engine.faults, win.engine.last_fault = 3, "ValueError: a voice went wrong"
        win._check_audio()
        assert "Audio error" in win.controls.status.full_text
        assert "a voice went wrong" in win.controls.status.full_text
        win.controls.status.setText("")
        win._check_audio()                                # said once per new fault
        assert win.controls.status.full_text == ""

        # A closed window does nothing more. Its timers (the redraws, the
        # FX panel's poll, the fault watch) all stop: left running, they keep
        # calling into a window that is gone, and when Python then frees that
        # window in the middle of one of those calls, the process dies.
        ticking = [t for t in win.findChildren(QtCore.QTimer) if t.isActive()]
        assert len(ticking) >= 4, "expected the redraw, poll and watch timers to be running"
        assert win.close() is True
        ticking = [t for t in win.findChildren(QtCore.QTimer) if t.isActive()]
        assert ticking == [], f"{len(ticking)} timers still running after close"
        assert not panel.isVisible()
    finally:
        sd.OutputStream = orig


def test_an_unsaved_take_is_never_dropped_without_asking():
    """When a take cannot be saved and the player gives up choosing another
    place, it is still held. Closing the window, or pressing Rec again, then
    asks before throwing it away, and "no" keeps it."""
    import os
    import tempfile
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    from PySide6 import QtWidgets
    from synthet import app as app_module
    real_new_path = app_module._new_take_path
    folder = tempfile.mkdtemp()
    app_module._new_take_path = lambda: folder          # a folder: cannot be written
    try:
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        out = np.zeros((256, 2), dtype=np.float32)
        win = app_module.Main()
        win._ask_take_path = lambda path, exc: ""          # the player gives up
        asked = []
        answer = [False]
        win._confirm = lambda title, text: asked.append(title) or answer[0]

        def play(blocks):
            win.engine.pluck(0, 1.0)
            for _ in range(blocks):
                win.engine._callback(out, 256, None, None)

        # Closing while recording, and the save fails.
        win.controls.btnRec.click()
        assert win.engine.recording
        play(3)
        assert win.close() is False, "the window closed with the take unsaved"
        assert len(asked) == 1 and win.engine.has_take()
        assert not win.engine.recording and not win.controls.btnRec.isChecked()

        # Rec again: the save is tried, fails, and "no" means no new recording.
        win.controls.btnRec.click()
        assert len(asked) == 2 and win.engine.has_take(), "Rec threw the unsaved take away"
        assert not win.engine.recording and not win.controls.btnRec.isChecked()
        assert "not saved" in win.controls.status.full_text.lower()

        # "Yes" does throw it away and record.
        answer[0] = True
        win.controls.btnRec.click()
        assert len(asked) == 3 and win.engine.recording and win.controls.btnRec.isChecked()
        play(2)
        # ...and on closing, "yes" closes.
        assert win.close() is True and len(asked) == 4

        # A take that saves is never asked about.
        app_module._new_take_path = lambda: os.path.join(folder, "fine.wav")
        win = app_module.Main()
        win._confirm = lambda title, text: asked.append(title) or False
        win.controls.btnRec.click(); play(2)
        assert win.close() is True and len(asked) == 4
        assert os.path.isfile(os.path.join(folder, "fine.wav"))

        # Cleaning up after a failed save removes the empty file the app made
        # to hold the name, and no other: not an empty file of the player's
        # own that they then pointed the save at.
        theirs = os.path.join(folder, "mine.wav")
        open(theirs, "w").close()
        ours = os.path.join(folder, "take.wav")
        app_module._new_take_path = lambda: ours
        win = app_module.Main()
        win._confirm = lambda title, text: True

        def cannot_write(path):
            raise OSError("the disk is full")

        win.engine.render_wav = cannot_write
        offers = iter([theirs, ""])
        win._ask_take_path = lambda path, exc: next(offers, "")
        win.controls.btnRec.click(); play(2)
        win.controls.btnRec.click()                        # stop: save fails twice, then give up
        assert not os.path.exists(ours), "the app's own empty placeholder was left behind"
        assert os.path.exists(theirs), "the player's own empty file was deleted"
        win.close()
    finally:
        sd.OutputStream = orig
        app_module._new_take_path = real_new_path


def test_strings_are_plucked_on_the_way_in_and_drags_end_where_they_end():
    """Coming onto the strings exactly on a string's line is arriving on it:
    it plucks. And a right-button release far from the press is a drag, even
    if no move was seen in between."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from synthet.audio_engine import AudioEngine
        from synthet.input_router import InputRouter
        from synthet.surfaces import EnvelopeEditor, PerformanceSurface
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        engine = AudioEngine(n_strings=6)
        router = InputRouter(engine, n_strings=6)
        plucked = []
        engine.pluck = lambda string, velocity=1.0, **kw: plucked.append(string)
        none, right = QtCore.Qt.NoButton, QtCore.Qt.RightButton

        s = PerformanceSurface(router, n_strings=6)
        s.resize(700, 251)
        rows = s._string_rows()

        def move(x, y):
            s.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(x, y), none, none,
                QtCore.Qt.NoModifier))

        def enter(x, y):
            plucked.clear()
            at = QtCore.QPointF(x, y)
            s.enterEvent(QtGui.QEnterEvent(at, at, at))

        class Pen:
            def __init__(self, x, y, kind=QtCore.QEvent.TabletMove):
                self._at, self._kind = QtCore.QPointF(x, y), kind
            def position(self): return self._at
            def pressure(self): return 0.5
            def type(self): return self._kind
            def accept(self): pass

        # Over the edge of the surface, exactly at a string's height.
        s.rest_strips = False
        enter(0, rows[1])
        assert plucked == [1], "came in on string 1 and it stayed silent"
        move(0, rows[1] + 20)
        assert plucked == [1], "and leaving it does not pluck it again"
        enter(0, rows[1] + 7)                             # between strings: nothing yet
        assert plucked == []
        move(0, rows[2])
        assert plucked == [2]

        # Out of a rest strip, sideways along a string's line.
        s.rest_strips = True
        lo, hi = s._strings_span()
        enter(lo - 30, rows[3])
        assert plucked == []                              # still in the strip
        move(lo + 30, rows[3])
        assert plucked == [3], "slid in along string 3 and it stayed silent"
        move(lo + 30, rows[3] + 15)
        assert plucked == [3]
        # The reviewer's case: a pen comes in on a slant and reaches the
        # string's end exactly, then carries on down.
        plucked.clear()
        s.tabletEvent(Pen(lo - 10, rows[2] - 10))
        s.tabletEvent(Pen(lo, rows[2]))
        s.tabletEvent(Pen(lo, rows[2] + 10))
        s.tabletEvent(Pen(lo, rows[2] + 10, QtCore.QEvent.TabletRelease))
        assert plucked == [2], f"a pen arriving on string 2's end plucked {plucked}"

        # Arriving is coming from somewhere else. A pointer that is already
        # on a string and is nudged along it has not arrived again. A click
        # on the string is a pluck of its own: one, however the button is
        # then let go and the pointer nudged.
        left = QtCore.Qt.LeftButton

        def click(x, y):
            for kind, held in ((QtCore.QEvent.MouseButtonPress, left),
                               (QtCore.QEvent.MouseButtonRelease, none)):
                handler = (s.mousePressEvent if kind == QtCore.QEvent.MouseButtonPress
                           else s.mouseReleaseEvent)
                handler(QtGui.QMouseEvent(kind, QtCore.QPointF(x, y), left, held,
                                          QtCore.Qt.NoModifier))

        for strips in (True, False):
            s.rest_strips = strips
            x = (lo + 30) if strips else 30
            enter(x, rows[1] - 9)
            move(x, rows[1])                              # down onto string 1
            assert plucked == [1]
            move(x + 1, rows[1])
            assert plucked == [1], "a nudge along the string plucked it again"
            click(x + 1, rows[1])
            move(x + 2, rows[1]); move(x + 3, rows[1])
            assert plucked == [1, 1], \
                f"one arrival on string 1, a click and a nudge gave {len(plucked)} plucks (strips {strips})"
        s.timer.stop()

        # A pen has no way to say it has come onto the surface: the first
        # place it is seen is where it came in. Without rest strips too.
        pen = PerformanceSurface(router, n_strings=6)
        pen.resize(700, 251)
        pen.rest_strips = False
        plucked.clear()
        pen.tabletEvent(Pen(0, rows[4]))                  # first seen on string 4, at the edge
        pen.tabletEvent(Pen(0, rows[4] - 12))
        assert plucked == [4], f"a pen first seen on string 4 plucked {plucked}"
        pen.tabletEvent(Pen(0, rows[4] - 12, QtCore.QEvent.TabletRelease))
        pen.tabletEvent(Pen(3, rows[4] - 12))             # lifted and put down between strings
        pen.tabletEvent(Pen(3, rows[4] - 5))
        assert plucked == [4]
        pen.tabletEvent(Pen(3, rows[4]))                  # and moved back onto it: that is arriving
        assert plucked == [4, 4]
        pen.tabletEvent(Pen(3, rows[4], QtCore.QEvent.TabletPress))
        pen.tabletEvent(Pen(3, rows[4], QtCore.QEvent.TabletRelease))
        pen.tabletEvent(Pen(4, rows[4]))                  # pressed, lifted, nudged along it
        assert plucked == [4, 4], "pressing and lifting the pen on a string plucked it again"
        # The mouse coming onto the surface says nothing about the pen: a pen
        # resting on a string has not arrived again because of it.
        at = QtCore.QPointF(300, rows[1] + 15)
        pen.enterEvent(QtGui.QEnterEvent(at, at, at))
        pen.tabletEvent(Pen(4, rows[4], QtCore.QEvent.TabletRelease))
        pen.tabletEvent(Pen(5, rows[4]))
        assert plucked == [4, 4], "the mouse coming in made the resting pen arrive again"
        # The pen going off the surface and coming back is arriving.
        pen.leaveEvent(QtCore.QEvent(QtCore.QEvent.Leave))
        pen.tabletEvent(Pen(0, rows[2]))
        assert plucked == [4, 4, 2], "a pen that left and came back on string 2 did not pluck it"
        # ...and the mouse leaving does not arm the pen.
        pen.tabletEvent(Pen(0, rows[2], QtCore.QEvent.TabletRelease))
        move_at = QtCore.QPointF(300, rows[1] + 15)
        pen.mouseMoveEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove, move_at, none, none, QtCore.Qt.NoModifier))
        pen.leaveEvent(QtCore.QEvent(QtCore.QEvent.Leave))
        pen.tabletEvent(Pen(1, rows[2]))
        assert plucked == [4, 4, 2]
        pen.timer.stop()

        # The envelope editor: press, then a release far away with no move.
        ed = EnvelopeEditor(engine)
        ed.resize(600, 200)
        lane = engine.automation.lane("gain")
        curve = [(1.0, 0.25), (5.0, 0.75)]
        lane.set_points(curve)

        def button(kind, x, y, held):
            handler = (ed.mousePressEvent if kind == QtCore.QEvent.MouseButtonPress
                       else ed.mouseReleaseEvent)
            handler(QtGui.QMouseEvent(kind, QtCore.QPointF(x, y), right, held,
                                      QtCore.Qt.NoModifier))

        for dx, dy in ((50, 0), (0, 50), (-30, 30)):
            button(QtCore.QEvent.MouseButtonPress, 300, 100, right)
            button(QtCore.QEvent.MouseButtonRelease, 300 + dx, 100 + dy, none)
            assert lane.points() == curve, f"a release {dx},{dy} px away reset the lane"
        button(QtCore.QEvent.MouseButtonPress, 300, 100, right)
        button(QtCore.QEvent.MouseButtonRelease, 301, 101, none)
        assert lane.points() == []                        # a real click still resets
        ed.timer.stop()
    finally:
        sd.OutputStream = orig


def test_saved_keys_are_checked_against_what_qt_calls_them():
    """The app drops saved bindings that name no real key, so the action
    keeps a key that works."""
    import json
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets
        from synthet import app as app_module, keymap as km
        from synthet.surfaces import is_key_name
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        for name in ("Up", "F5", "PgDown", "Space", "Backspace", "A", "7", "É"):
            assert is_key_name(name), name
        for name in ("Banana", "tab", "up", "F99", "", "Ctrl+Z", "Up, Down"):
            assert not is_key_name(name), name

        class Prefs:                      # as much of QSettings as the app uses
            def __init__(self, values): self.values = dict(values)
            def value(self, key): return self.values.get(key)
            def setValue(self, key, value): self.values[key] = value

        saved = {"root_1": "Banana", "root_2": "tab", "root_3": "Up", "pluck_1": "F5"}
        win = app_module.Main(prefs=Prefs({app_module.KEYS_KEY: json.dumps(saved)}))
        keys = win.router.keymap
        assert keys.key("root_1") == km.DEFAULT_KEYS["root_1"]
        assert keys.key("root_2") == km.DEFAULT_KEYS["root_2"]
        assert keys.key("root_3") == "Up" and keys.key("pluck_1") == "F5"
        assert keys.action(km.PITCH, "A") == "root_1"
        win.close()

        # Whatever the Controls window can save must come back. The German ß
        # is the test: its capital is two letters ("SS"), which is not a key.
        from PySide6 import QtCore, QtGui
        from synthet.surfaces import key_name
        sharp_s = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_ssharp,
                                  QtCore.Qt.NoModifier, "ß")
        named = key_name(sharp_s)
        assert len(named) == 1 and is_key_name(named), f"the ß key is called {named!r}"
        prefs = Prefs({})
        win = app_module.Main(prefs=prefs)
        win.router.keymap.bind("root_1", named)
        win._on_keys_changed()                             # what the Controls window does
        win.close()
        again = app_module.Main(prefs=prefs)               # the next run
        assert again.router.keymap.key("root_1") == named, \
            f"a binding to ß came back as {again.router.keymap.key('root_1')!r}"
        chords = []
        again.engine.set_chord = lambda root, quality="maj", ring_out=False: chords.append(root)
        again.surface.keyPressEvent(sharp_s)
        assert len(chords) == 1, "and the key no longer played its chord"
        # Other keys whose name is one typed character, any layout.
        for typed in ("ä", "é", "ñ", "ø", "я", "+", "#", "ŉ"):
            ev = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, 0x01000000 - 1,
                                 QtCore.Qt.NoModifier, typed)
            name = key_name(ev)
            assert len(name) == 1 and is_key_name(name) and km.can_bind(name), (typed, name)
            assert km.normalize_key(typed) == name, (typed, km.normalize_key(typed), name)
        # What a MIDI keyboard's notes do is remembered the same way: it
        # comes playing the strings, and a change is there on the next run
        # (also where the setting comes back as text, as on some systems).
        assert again.midi_plays is True and app_module.MIDI_PLAYS_KEY not in prefs.values
        again.set_midi_plays(False)
        assert prefs.values[app_module.MIDI_PLAYS_KEY] is False
        again.close()
        third = app_module.Main(prefs=prefs)
        assert third.midi_plays is False, "the MIDI choice was not remembered"
        third.close()
        for stored, plays in (("false", False), ("true", True), (True, True)):
            fourth = app_module.Main(prefs=Prefs({app_module.MIDI_PLAYS_KEY: stored}))
            assert fourth.midi_plays is plays, stored
            fourth.close()
    finally:
        sd.OutputStream = orig


def test_the_app_says_which_sound_it_got():
    """The app asks for the low-latency stream. A fallback must not pass for
    the real thing: when the low-latency system is there but could not be
    used, the status line says so with the delay; and the FX panel always
    shows which sound system is in use and its latency."""
    orig, orig_seam = sd.OutputStream, audio_engine._low_latency_output

    class Stream(DummyStream):
        refuse = False

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.low = "device" in k
            self.latency = 0.0353 if self.low else 0.1872
            if self.low and Stream.refuse:
                raise sd.PortAudioError("Invalid device")

    sd.OutputStream = Stream
    try:
        from PySide6 import QtWidgets
        from synthet import app as app_module
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app_module.LOW_LATENCY = True                      # as the app ships
        audio_engine._low_latency_output = lambda: (7, "Windows WASAPI", None)

        win = app_module.Main()
        assert win.engine.stream.low and win.engine.audio_system == "Windows WASAPI"
        assert "delay" not in win.controls.status.full_text.lower()
        win._on_fx()
        foot = win.fx_panel.dropouts.text()
        assert "Windows WASAPI" in foot and "35 ms" in foot, foot
        win.close()

        # Refused: there is sound, on the old stream, and the player is told.
        Stream.refuse = True
        win = app_module.Main()
        assert win.engine.stream is not None and not win.engine.stream.low
        said = win.controls.status.full_text
        assert "187 ms" in said and "Invalid device" in said, said
        assert win.fxbar.btnPlay.isEnabled() and win.controls.btnRec.isEnabled()
        win._on_fx()
        assert "187 ms" in win.fx_panel.dropouts.text()
        win.close()

        # No such sound system on this machine: nothing to say.
        Stream.refuse = False
        audio_engine._low_latency_output = lambda: None
        win = app_module.Main()
        assert "delay" not in win.controls.status.full_text.lower()
        assert win.engine.low_latency_refused == ""
        win.close()

        # Switched off in the app: it does not ask at all.
        def must_not_be_called():
            raise AssertionError("the app looked for a low-latency system while switched off")

        audio_engine._low_latency_output = must_not_be_called
        app_module.LOW_LATENCY = False
        win = app_module.Main()
        assert win.engine.stream is not None and not win.engine.stream.low
        win.close()
    finally:
        sd.OutputStream = orig
        audio_engine._low_latency_output = orig_seam
        _app.LOW_LATENCY = False


def test_the_self_test_notices_a_bank_that_makes_no_sound():
    """The build's self-test plays a strum on every voice bank. A bank that
    renders silence must fail it, even right after a bank that rang."""
    import importlib.util
    import os
    import tempfile
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "..", "packaging", "windows", "launcher.py")
    spec = importlib.util.spec_from_file_location("synthet_launcher", path)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    from synthet.modulokoto import ModuloKotoSynth
    from synthet.synth import StringSynth
    orig = sd.OutputStream
    platform = os.environ.get("QT_QPA_PLATFORM")

    def window_line(report):
        launcher._self_test(report)
        with open(report, encoding="utf-8") as f:
            text = f.read()
        return text[text.index("window"):].splitlines()[0], text

    try:
        # The self-test also opens the stream the app would get, to report
        # which sound system and latency the built exe ends up with. Here
        # that must not touch a real sound card.
        sd.OutputStream = DummyStream
        report = os.path.join(tempfile.mkdtemp(), "report.txt")
        line, text = window_line(report)
        assert "[OK]   window" in text, f"the self-test fails on a healthy app:\n{text}"
        assert "[OK]   sound:" in text, f"the self-test does not say which sound it got:\n{text}"
        for bank in (ModuloKotoSynth, StringSynth):       # the second and the third it plays
            real = bank.render
            bank.render = lambda self, frames: np.zeros(frames)
            try:
                line, text = window_line(report)
            finally:
                bank.render = real
            assert "[FAIL] window" in text and "no sound" in text, \
                f"a silent {bank.__name__} passed the self-test: {line}"
    finally:
        sd.OutputStream = orig
        if platform is None:
            os.environ.pop("QT_QPA_PLATFORM", None)
        else:
            os.environ["QT_QPA_PLATFORM"] = platform


def test_a_newcomers_first_moves_are_heard():
    """Someone who has just opened the window sweeps the mouse slowly over
    the strings, clicks one, presses a key. Each of those has to pluck and to
    reach the sound card above a floor, at the volume the app opens with;
    and the window has to show that sound is going out, and to which device.
    (The first two downloads were silent for a click and for every key in
    the opening mode, and no test played anything but the loudest strum.)"""
    orig, orig_name = sd.OutputStream, audio_engine._device_name
    sd.OutputStream = DummyStream
    audio_engine._device_name = lambda device=None: "Speakers (Test Audio)"
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from synthet import app as app_module
        from synthet import firstsound
        from synthet.input_router import CLICK_REACH, CLICK_VELOCITY
        from synthet.levels import DEFAULT_MASTER_PERCENT, master_amp
        from synthet.modulokoto import ModuloKotoSynth
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = app_module.Main()
        win.show()
        for _ in range(5):
            qapp.processEvents()
        out = np.zeros((256, 2), dtype=np.float32)

        def blocks(n):
            for _ in range(n):
                win.engine._callback(out, 256, None, None)

        # The output label survives messages in the status field.
        said = win.controls.output.full_text
        assert said == "Sound: Speakers (Test Audio)", said
        win.controls.status.setText("Saved session.json")
        assert win.controls.output.full_text == said
        assert "Speakers (Test Audio)" in win.controls.level.toolTip()
        win._on_fx()
        assert "Speakers (Test Audio)" in win.fx_panel.dropouts.text()
        win.fx_panel.close()

        # The moves, as the app opens: its own volume, mode and synth.
        assert win.engine.master == master_amp(DEFAULT_MASTER_PERCENT)
        assert win.router.mode.name == "MOUSE_STRUM" and win.router.hover_strum
        heard = firstsound.measure(win)
        assert not firstsound.problems(heard), firstsound.problems(heard)
        assert [h.move for h in heard if h.synth == win.engine.synth_name] == [
            "slow sweep", "click on a string", "the 4 key", "the 7 key, all the strings"]
        assert {h.synth for h in heard} == set(win.engine.SYNTHS), "every synth is played"
        assert all((h.move, h.synth) in firstsound.FLOORS for h in heard), \
            "a move is measured and held to nothing"
        # Measuring leaves the window as it found it.
        assert win.engine.synth_name == "modulokoto" == win.controls.synth_name()
        assert win.router.mode.name == "MOUSE_STRUM" and not win.engine.muted
        assert "pluck" not in vars(win.engine) and win.surface.rest_strips is None

        # It notices a first sound that has gone quieter, and one that is gone.
        win.engine.set_master(DEFAULT_MASTER_PERCENT - 20)          # 8 dB down
        said = firstsound.problems(firstsound.measure(win))
        assert len(said) == len(heard) and all("under its floor" in line for line in said), said
        win.engine.set_master(DEFAULT_MASTER_PERCENT)
        real = ModuloKotoSynth.render
        ModuloKotoSynth.render = lambda self, frames: np.zeros(frames)
        try:
            said = firstsound.problems(firstsound.measure(win))
        finally:
            ModuloKotoSynth.render = real
        assert sum("modulokoto made no sound" in line for line in said) == 4, said

        # The meter beside Vol follows what the sound card is given.
        meter = win.controls.level
        blocks(300)
        win._show_level()
        assert meter.lit() == 0.0, "silence shows on the meter"
        win.engine.pluck(2, 0.25)                    # the quietest pluck there is
        blocks(4)
        win._show_level()
        quiet = meter.lit()
        assert quiet > 0.2, f"a slow pluck barely shows on the meter ({quiet:.2f})"
        win.engine.pluck(2, 1.0)
        blocks(4)
        win._show_level()
        assert meter.lit() > quiet, "a hard pluck shows no more than a soft one"
        # It shows nothing when no block has been made since the last look
        # (a stream that has stopped asking), whatever the last block held.
        win._show_level()
        assert meter.lit() == 0.0, "the meter held a level with no audio being made"
        # And nothing while muted, once what was showing has fallen back:
        # nothing is going out.
        win.controls.btnMute.click()
        blocks(300)
        win.engine.pluck(2, 1.0)
        blocks(4)
        win._show_level()
        assert meter.lit() == 0.0, "the meter moved while muted"
        win.controls.btnMute.click()
        assert not meter.grab().isNull()
        assert meter.fraction(1.0) == 1.0 and meter.fraction(0.0) == 0.0
        assert abs(meter.fraction(10 ** (-30 / 20)) - 0.5) < 1e-9, "the scale is decibels"

        # A click plucks the string it is on, once, and only while the
        # mouse strums.
        s = win.surface
        plucked = []
        win.engine.pluck = lambda string, velocity=1.0, burst=True: plucked.append(
            (string, velocity, burst))
        left, none = QtCore.Qt.LeftButton, QtCore.Qt.NoButton
        press, move, release = (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseMove,
                                QtCore.QEvent.MouseButtonRelease)

        def send(kind, x, y, button, held):
            handler = {press: s.mousePressEvent, move: s.mouseMoveEvent,
                       release: s.mouseReleaseEvent}[kind]
            at = QtCore.QPointF(x, y)
            handler(QtGui.QMouseEvent(kind, at, at, button, held, QtCore.Qt.NoModifier))

        assert CLICK_VELOCITY < ModuloKotoSynth.BURST_FROM, "a click is a clean note on the koto"
        rows, x = s._string_rows(), s.width() / 2
        # Two pixels inside the reach, measured on the gap the press is in
        # (rows are whole pixels, so one gap can be a pixel wider than the next).
        gap = rows[4] - rows[3]
        reach = int(gap * CLICK_REACH) - 2
        assert reach >= 1, "the strings are too close together for this test"
        for hover, strips in ((True, False), (True, True), (False, False)):
            win.router.hover_strum, s.rest_strips = hover, strips
            s._last["mouse"] = None
            win.router.pointer_released("mouse")
            del plucked[:]
            send(press, x, rows[4] - reach, left, left)          # beside the line, within reach
            assert plucked == [(4, CLICK_VELOCITY, False)], (hover, strips, plucked)
            # Dragging on from the click, over the line it was beside, does
            # not pluck that string again; the next string down plucks.
            send(move, x, rows[4] + 3, none, left)
            assert len(plucked) == 1, \
                f"the clicked string plucked again on the way off it: {plucked} ({hover}, {strips})"
            send(move, x, rows[5] + 2, none, left)
            assert [p[0] for p in plucked] == [4, 5], (hover, strips, plucked)
            send(release, x, rows[5] + 2, left, none)
            del plucked[:]
            send(press, x, rows[2] + gap // 2, left, left)       # between two strings
            send(release, x, rows[2] + gap // 2, left, none)
            assert plucked == [], f"a click between two strings plucked {plucked}"
        # The right button plucks as the left one does, and starts no stroke:
        # dragging on with it held plucks nothing more.
        right = QtCore.Qt.RightButton
        for hover in (True, False):
            win.router.hover_strum, s.rest_strips = hover, False
            s._last["mouse"] = None
            win.router.pointer_released("mouse")
            del plucked[:]
            send(press, x, rows[1] + reach, right, right)
            assert plucked == [(1, CLICK_VELOCITY, False)], (hover, plucked)
            send(release, x, rows[1] + reach, right, none)
            send(press, x, rows[2] + gap // 2, right, right)     # between two strings
            send(release, x, rows[2] + gap // 2, right, none)
            assert len(plucked) == 1, f"a right-click between two strings plucked {plucked}"
        win.router.hover_strum = False
        send(press, x, rows[1], right, right)
        send(move, x, rows[3] + 2, none, right)                  # a right-drag is not a strum
        send(release, x, rows[3] + 2, right, none)
        assert [p[0] for p in plucked] == [1, 1], plucked
        del plucked[:]
        # With the rest strips showing, a click in a strip is not on a string.
        win.router.hover_strum, s.rest_strips = True, True
        lo, _hi = s._strings_span()
        send(press, lo / 2, rows[2], left, left)
        send(release, lo / 2, rows[2], left, none)
        assert plucked == [], "a click in a rest strip plucked a string"
        s.rest_strips = None
        # While the mouse bends the pitch, a click is a bend, not a pluck.
        win.router.set_mode("MOUSE_PITCH")
        send(press, x, rows[2], left, left)
        send(release, x, rows[2], left, none)
        assert plucked == []
        del win.engine.pluck
        win.close()
    finally:
        sd.OutputStream = orig
        audio_engine._device_name = orig_name


def test_first_steps_walk_a_newcomer_to_a_sound():
    """The first time the app runs on a machine, the strings panel walks the
    player through making a sound, moved on by the real mouse and keys. It
    is skipped with a click, does not come back unasked, can be asked for in
    Settings, and is not there at all where nothing is remembered (the other
    tests, the build's self-test). Settings is in tabs, with a Help tab."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from PySide6.QtTest import QTest
        from synthet import app as app_module
        from synthet import settings as settings_module
        from synthet.settings import SettingsDialog
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        class Prefs:                      # as much of QSettings as the app uses
            def __init__(self, values=()): self.values = dict(values)
            def value(self, key): return self.values.get(key)
            def setValue(self, key, value): self.values[key] = value

        # Nothing remembered at all: no first steps.
        plain = app_module.Main()
        assert plain.surface.guide is None
        plain.close()

        prefs = Prefs()
        win = app_module.Main(prefs=prefs)
        win.resize(1100, 620)
        win.show()
        for _ in range(5):
            qapp.processEvents()
        s = win.surface
        s.rest_strips = False
        guide = s.guide
        assert guide is not None and guide.step == "sweep", "a first run did not start the steps"
        assert app_module.FIRST_STEPS_KEY not in prefs.values, "remembered before they were done"
        assert s._guide_caption(guide) == "Move the mouse up and down across the strings."

        def frame():
            s._tick()
            return s.grab().toImage()

        # The caption is on the panel, in the readout's place, with Skip.
        image = frame()
        assert s._skip_rect is not None and s._skip_rect.top() == 0
        band = s._skip_rect.height()
        amber = sum(1 for x in range(8, 400) for y in range(2, band - 1)
                    if image.pixelColor(x, y).red() > 200 and image.pixelColor(x, y).blue() < 190)
        assert amber > 80, "the caption is not drawn"
        rows = s._string_rows()
        assert band <= rows[0], "at this size the caption fits above the first string"

        def move(y, held=QtCore.Qt.NoButton):
            s.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(300, y),
                QtCore.Qt.NoButton, held, QtCore.Qt.NoModifier))

        def click(x, y):
            for kind in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease):
                handler = s.mousePressEvent if kind == QtCore.QEvent.MouseButtonPress \
                    else s.mouseReleaseEvent
                handler(QtGui.QMouseEvent(kind, QtCore.QPointF(x, y), QtCore.Qt.LeftButton,
                                          QtCore.Qt.LeftButton, QtCore.Qt.NoModifier))

        # 1. A sweep down across the strings.
        move(rows[0] - 4)
        for row in rows[:4]:
            move(row + 3)
        assert guide.step == "click", guide.step
        assert s._guide_caption(guide) == "Now click on one string."
        frame()
        # 2. A click on a string (a sweep no longer counts).
        move(rows[4] + 3)
        assert guide.step == "click"
        click(300, rows[2])
        assert guide.step == "key"
        assert "1 2 3 4 5 6" in s._guide_caption(guide)
        # Each string has its own number key drawn at its left end.
        assert guide.labels(s._guide_keys) == {n: str(n + 1) for n in range(6)}
        image = frame()
        left_end, _ = s._strings_span()
        for row in rows:
            amber = sum(1 for x in range(left_end + 14, left_end + 40)
                        for y in range(row - 10, row + 10)
                        if image.pixelColor(x, y).red() > 200 and image.pixelColor(x, y).blue() < 190)
            assert amber > 20, f"no key is drawn on the string at {row}"
        # 3. A number key.
        s.setFocus()
        QTest.keyClick(s, QtCore.Qt.Key_4)
        assert guide.step == "chord" and "A S D F G H J K" in s._guide_caption(guide)
        # 4. A chord key, then a strum.
        QTest.keyClick(s, QtCore.Qt.Key_D)
        assert "strum again" in s._guide_caption(guide)
        move(rows[5] + 8)
        for row in reversed(rows[2:6]):
            move(row - 3)
        assert guide.step == "choke"
        # The key that stops the strings mutes when held: muted, the steps
        # say so and how to undo it.
        win.controls.btnMute.setChecked(True)
        assert s._guide_caption(guide).startswith("The sound is muted.")
        frame()
        win.controls.btnMute.setChecked(False)
        assert s._guide_caption(guide) == "Press Space to stop the strings."
        # In a mode where the mouse does not strum, they wait.
        win.router.set_mode("MOUSE_PITCH")
        from synthet import firststeps
        assert f'"{firststeps.strum_mode()}" in the Mode list' in s._guide_caption(guide)
        frame()
        win.router.set_mode("MOUSE_STRUM")
        # 5. Space. That is everything asked for, so the steps are seen from
        # here: closing the app while the goodbye is still up does not bring
        # them back. The goodbye goes by itself.
        QTest.keyClick(s, QtCore.Qt.Key_Space)
        assert guide.step == "last" and not guide.done and s.guide is guide
        assert prefs.values[app_module.FIRST_STEPS_KEY] is True
        # The goodbye has a button into the demo, left of Skip, drawn to be
        # seen (filled, amber).
        image = frame()
        offer, skip = s._offer_rect, s._skip_rect
        assert guide.offer() == "Play the demo" and offer is not None
        assert offer.right() <= skip.left() and offer.width() > 80 and offer.left() > s.width() / 2
        face = image.pixelColor(offer.left() + 6, offer.center().y())
        assert face.red() > 200 and face.green() > 180 and face.blue() < 190, "not drawn to be seen"
        closed_early = app_module.Main(prefs=prefs)
        assert closed_early.surface.guide is None, "finished, closed, and shown again"
        closed_early.close()
        guide.tick(guide._now + 60.0)
        assert s.guide is None and prefs.values[app_module.FIRST_STEPS_KEY] is True
        image = frame()
        assert s._skip_rect is None, "the steps are over and Skip is still there"

        # The next run on this machine: no steps.
        win.close()
        again = app_module.Main(prefs=prefs)
        assert again.surface.guide is None
        for stored in ("true", True):
            later = app_module.Main(prefs=Prefs({app_module.FIRST_STEPS_KEY: stored}))
            assert later.surface.guide is None, stored
            later.close()

        # Asked for again in Settings, Help: the window closes and they start.
        again.resize(1100, 620)
        again.show()
        for _ in range(5):
            qapp.processEvents()
        s = again.surface
        s.rest_strips = False
        opened = []
        dlg = SettingsDialog(again.router, again, on_controls=lambda: None, surface=s,
                             envelope=again.envelope, midi=again,
                             on_first_steps=again.start_first_steps,
                             details=again.report_details, open_url=opened.append)
        names = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
        assert names == ["Playing", "On screen", "Help"], names
        dlg.btnFirstSteps.click()
        assert s.guide is not None and s.guide.step == "sweep"
        assert dlg.result() == QtWidgets.QDialog.DialogCode.Accepted, "the window stayed open"
        # Skip is a click on the caption's right end. It plucks nothing, and
        # the steps are over for good.
        s._tick(); s.grab()
        plucked = []
        again.engine.pluck = lambda *a, **k: plucked.append(a)
        again.engine.play_note = lambda *a, **k: plucked.append(a)
        skip = s._skip_rect.center()
        assert s._offer_rect is None, "the demo is offered before the steps are done"
        click(skip.x(), skip.y())            # `s` is this window's panel by now
        assert s.guide is None and plucked == [], (s.guide, plucked)
        assert prefs.values[app_module.FIRST_STEPS_KEY] is True
        # The button into the demo, at the goodbye: a click on it ends the
        # steps and starts the demo, and plucks nothing itself.
        again.start_first_steps()
        steps = s.guide
        s._tick()                            # the clock is running, as on screen
        for kind in ["sweep"] * 4 + ["click", "key", "chord"] + ["sweep"] * 3 + ["choke"]:
            steps.note(kind, 0)
        s._tick(); s.grab()
        offer = s._offer_rect.center()
        click(offer.x(), offer.y())
        assert steps.done and plucked == []
        assert s.guide is not None and s.guide is again._demo and s.guide.stop_loud, \
            "the button at the goodbye did not start the demo"
        s._tick(); s.grab()
        assert s._offer_rect is None, "a demo has no second button"
        s.guide.skip()
        assert s.guide is None
        del again.engine.pluck, again.engine.play_note

        # Help: a report opens the issues page (in the browser; here, a
        # list), and the details line says which app and where its sound goes.
        dlg.btnReport.click()
        assert [url.toString() for url in opened] == [settings_module.REPORT_URL]
        assert settings_module.REPORT_URL.endswith("/synthet-adc/issues")
        line = again.report_details()
        from synthet import __version__
        assert line.startswith(f"synthet-adc {__version__} ") and "Sound:" in line and "MIDI:" in line
        dlg.btnCopy.click()
        assert QtWidgets.QApplication.clipboard().text() == line
        assert dlg.btnControls is not None and dlg.btnAbout is not None
        # On its own it still opens, with the tabs that have something on them.
        bare = SettingsDialog(again.router)
        assert [bare.tabs.tabText(i) for i in range(bare.tabs.count())] == ["Playing", "Help"]
        assert bare.btnFirstSteps is None and bare.btnCopy is None and bare.btnControls is None

        # On a panel too short for the caption above the first string, it is
        # still written (over the top string, which shows through), and Skip
        # is still there to click.
        again.start_first_steps()
        again.resize(again.minimumSize())
        for _ in range(8):
            qapp.processEvents()
        s._tick(); s.grab()
        assert s._skip_rect is not None and s._skip_rect.width() > 20
        assert s._skip_rect.right() <= s.width()
        s.guide.skip()
        assert s.guide is None
        again.close()
    finally:
        sd.OutputStream = orig


def test_the_app_plays_a_demo_of_itself():
    """Settings, Help can make the app play by itself: the demo is carried
    out through the window's own handlers, with its caption, its dot and
    the keys it presses drawn on the strings panel. The player can play
    along the whole time: their mouse, keys and choices work as ever, and
    only the demo's Stop button ends it. When it is over, what the demo
    itself changed is put back, and nothing the player set meanwhile.
    Load… plays a MIDI file or a demo's list as well as loading a session."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        import json
        import os
        import tempfile
        from PySide6 import QtWidgets, QtCore, QtGui
        from PySide6.QtTest import QTest
        from synthet import app as app_module
        from synthet import demo as demo_module
        from synthet import storage, surfaces
        from synthet.settings import SettingsDialog
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        class Clock:
            now = 300.0
            def perf_counter(self): return self.now

        real_time = surfaces.time
        clock = surfaces.time = Clock()
        win = app_module.Main()
        win.resize(1100, 620)
        win.show()
        for _ in range(5):
            qapp.processEvents()
        s = win.surface
        s.rest_strips = False
        out = np.zeros((256, 2), dtype=np.float32)
        warned = []
        win._warn = lambda title, text: warned.append((title, text))
        left, none = QtCore.Qt.LeftButton, QtCore.Qt.NoButton

        def run(seconds):
            for _ in range(int(round(seconds * 60))):
                clock.now += 1 / 60
                s._tick()
                win.engine._callback(out, 256, None, None)

        def press(x, y):
            s.mousePressEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseButtonPress, QtCore.QPointF(x, y), left, left,
                QtCore.Qt.NoModifier))
            s.mouseReleaseEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseButtonRelease, QtCore.QPointF(x, y), left, none,
                QtCore.Qt.NoModifier))

        def chord():
            return (win.router._chord_root, win.router.quality, s._pitch_label)

        # The player is in another mode, on a chord, with a bend on, when
        # they ask for the demo.
        win.router.set_mode("MOUSE_STRUM")
        QTest.keyClick(s, QtCore.Qt.Key_D)                 # the chord on E
        win.router.set_mode("MOUSE_PITCH")
        win.router._pitch_pointer(0.75, 0.5)               # and bent up, on top of it
        bend_before, chord_before = win.router.current_bend, chord()
        assert bend_before == 6.0 and chord_before[0] is not None
        win.engine._callback(out, 256, None, None)
        assert win.engine.synth.bend == 6.0
        fretted = list(win.engine.synth.base)

        # From Settings, Help: the window closes and the demo starts.
        dlg = SettingsDialog(win.router, win, on_demo=win.start_demo)
        assert dlg.btnDemo is not None and "Stop button" in dlg.btnDemo.toolTip()
        # A MIDI file is played from Load…, and Help says so: it has no
        # button of its own for one (the player asked for Load to do it).
        assert "Load" in dlg.btnDemo.toolTip() and SettingsDialog(win.router).btnDemo is None
        assert not hasattr(dlg, "btnFile")
        dlg.btnDemo.click()
        demo = s.guide
        assert demo is not None and win._demo is demo and demo.stop_loud
        assert dlg.result() == QtWidgets.QDialog.DialogCode.Accepted
        assert "snarl" in " ".join(text for _, text in demo._says), "on the koto it says so"
        run(0.1)
        assert win.router.mode.name == "MOUSE_STRUM", "the tour puts the app where the mouse strums"
        assert win.router.current_bend == bend_before, "a demo leaves the bend alone"

        # Its captions are short enough for the band. In characters, since a
        # test may run where the fonts are not the screen's: the longest is
        # 85, which with Windows' own font is about 590 pixels in the band's
        # largest type, against some 850 to write in at this size; in the
        # smallest window the panel allows it is written smaller and still
        # whole.
        for _, text in demo._says:
            shown = demo_module._filled(text, lambda prefix: " ".join(win.router.keymap.keys(prefix)))
            assert len(shown) <= 90 and "{" not in shown, shown
        # Its Stop button is the one thing that ends it, so it is a button
        # to be seen: at the right of the band, filled, in red.
        image = s.grab().toImage()
        stop = s._skip_rect
        assert stop is not None and stop.top() == 0 and stop.right() <= s.width()
        assert stop.width() >= 60 and stop.left() > s.width() * 0.8
        face = image.pixelColor(stop.left() + 6, stop.center().y())
        assert face.red() > 140 and face.green() < 90, "the Stop button is not drawn to be seen"

        # Playing along. The real mouse strums across the demo, a key
        # plucks, a click plucks, the mute mutes: and the demo goes on.
        plucked = []
        real_pluck = win.engine.pluck
        win.engine.pluck = lambda string, velocity=1.0, burst=True: (
            plucked.append((string, round(velocity, 2))), real_pluck(string, velocity, burst))[1]
        rows = s._string_rows()
        for y in [rows[0] - 5] + [row + 3 for row in rows]:
            s.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(300, y), none, none,
                QtCore.Qt.NoModifier))
        assert [string for string, _ in plucked] == [0, 1, 2, 3, 4, 5], \
            "the player's own strum did not play during the demo"
        QTest.keyClick(s, QtCore.Qt.Key_4)
        assert plucked[-1] == (3, 0.9)
        press(300, rows[2])
        assert plucked[-1][0] == 2 and len(plucked) == 8
        win.controls.btnMute.setChecked(True)
        win.controls.btnMute.setChecked(False)
        assert s.guide is demo and not demo.done, "playing along, or the mute, ended the demo"

        # The demo itself plays, at the strength its list gives.
        del plucked[:]
        while len(plucked) < 3:                            # into the first sweep
            run(0.05)
            assert s.guide is demo, "the demo ended before it plucked anything"
        assert plucked == [(0, 0.35), (1, 0.35), (2, 0.35)], plucked
        assert s._flash[2] > 0, "the strings the demo plucks light up"
        kind, place = demo.pointer()
        assert kind == "move" and 1.9 < place < 3.0, "the dot is where the hand is"
        # The keys it presses are shown, by the names they are bound to.
        while "root_1" not in demo.keys_down():
            run(0.1)
            assert s.guide is demo, "the demo ended before its chord keys"
        s.grab()
        assert s._guide_caption(demo).startswith("A chord key changes the notes")
        assert win.router._chord_root not in (None, chord_before[0])
        # The player picks a mode and a synth while it plays: it goes on.
        win.controls.mode.setCurrentIndex(win.controls.mode.findData("DUAL_ANALOG"))
        win.controls.synths["strings"].click()
        run(0.2)
        assert s.guide is demo and win.router.mode.name == "DUAL_ANALOG"
        assert win.engine.synth_name == "strings"

        # Stop: a click on its button. It plucks nothing, and the strings
        # the demo plucked last are let go (here, all of them: the player
        # has plucked none since). Nothing is choked: see
        # test_playback_keeps_what_is_the_players.
        del plucked[:]
        choked, let_go = [], []
        real_damp, real_release = win.engine.damp_all, win.engine.release_string
        win.engine.damp_all = lambda: (choked.append(1), real_damp())[1]
        win.engine.release_string = lambda string: (let_go.append(string), real_release(string))[1]
        s.grab()
        stop = s._skip_rect
        press(stop.center().x(), stop.center().y())
        assert s.guide is None and win._demo is None, "its Stop button did not stop the demo"
        assert plucked == [] and choked == [] and let_go == [0, 1, 2, 3, 4, 5], let_go
        win.engine.damp_all, win.engine.release_string = real_damp, real_release
        # What the player chose meanwhile is theirs and stays. What the demo
        # changed is put back: the chord, and with it the bend its chord
        # keys had taken off (the marker says what sounds).
        assert win.router.mode.name == "DUAL_ANALOG" and win.engine.synth_name == "strings"
        assert chord() == chord_before
        win.engine._callback(out, 256, None, None)
        assert list(win.engine.synth.base) == fretted, "the chord was not put back"
        assert win.router.current_bend == bend_before == win.engine.synth.bend
        assert s.pitch_marks()[0] == bend_before and not win.engine.muted
        s.grab()
        assert s._skip_rect is None
        win.controls.synths["modulokoto"].click()
        win.router.set_mode("MOUSE_PITCH")
        win.engine._callback(out, 256, None, None)

        # One demo at a time. Left alone it runs to its end, and then the
        # mode it had changed is put back too.
        assert win.start_demo()
        first = s.guide
        assert win.start_demo() and s.guide is not first and first.done
        run(s.guide.seconds + 0.5)
        assert s.guide is None and win.router.mode.name == "MOUSE_PITCH"
        assert chord() == chord_before and win.router.current_bend == bend_before
        # Asked for while muted, it plays unheard and says so: Mute is the
        # player's, and a demo does not take it off.
        win.controls.btnMute.setChecked(True)
        assert win.start_demo() and win.engine.muted and win.controls.btnMute.isChecked()
        assert s._guide_caption(s.guide).startswith("The sound is muted.")
        assert "Space" in s._guide_caption(s.guide)
        run(0.5)
        s.guide.skip()
        assert win.engine.muted and win.controls.btnMute.isChecked()
        win.controls.btnMute.setChecked(False)
        assert win.engine.faults == 0 and warned == []

        # Load…: a demo saved as a list, with a synth switch and notes in
        # it. It plays; the synth is put back at the end, no note is left
        # sounding, and the readout does not stay on the demo's last note.
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "mine.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"name": "Mine", "steps": [
                ["synth", "strings"], ["say", "Three notes."],
                ["note", 61, 0.6, 0.5], ["note", 66, 0.6, 0.5], ["note", 70, 0.6, 2.0],
                ["wait", 1.0]]}, f)
        assert win.open_file(path) and s.guide.name == "Mine"
        run(0.2)
        assert win.engine.synth_name == "strings" and win.controls.synth_name() == "strings"
        # (Notes that no string is tuned or fretted to, so they are the demo's.)
        assert sorted(n for n in win.engine.synth._held if n in (61, 66, 70)) == [61, 66, 70]
        assert sum(v.active for v in win.engine.synth.voices) == 3
        assert s._guide_caption(s.guide) == "Three notes." and s._pitch_label == "A#4"
        assert win.router.mode.name == "MOUSE_PITCH", "a list that names no mode changes none"
        run(3.0)
        assert s.guide is None and win.engine.synth_name == "modulokoto"
        assert win.controls.synth_name() == "modulokoto"
        win.engine._callback(out, 256, None, None)
        assert list(win.engine.synth.base) == fretted and chord() == chord_before
        assert win.router.current_bend == bend_before == win.engine.synth.bend
        # ...a MIDI file, where mido is installed...
        try:
            import mido
        except Exception:
            mido = None
        if mido is not None:
            song = mido.MidiFile(ticks_per_beat=480)
            track = mido.MidiTrack()
            song.tracks.append(track)
            for note in (62, 65, 69):
                track.append(mido.Message("note_on", note=note, velocity=90, time=0))
                track.append(mido.Message("note_off", note=note, velocity=0, time=240))
            midi_path = os.path.join(folder, "song.mid")
            song.save(midi_path)
            assert win.open_file(midi_path) and s.guide.name == "song.mid"
            assert win.controls.status.full_text == "Playing song.mid"
            run(0.1)
            assert 62 in win.engine.synth._held
            assert 62 in s._string_notes(s.guide)
            s.guide.skip()
            assert win.controls.status.full_text == ""
            assert s.guide is None
        # ...and a session, as it always did.
        saved = storage.session_dict(win.router, win.engine)
        saved["settings"]["pitch_range"] = 12.0
        session_path = os.path.join(folder, "session.json")
        with open(session_path, "w", encoding="utf-8") as f:
            json.dump(saved, f)
        saved["mode"], saved["synth"] = "DUAL_ANALOG", "bitstring"
        with open(session_path, "w", encoding="utf-8") as f:
            json.dump(saved, f)
        # Loaded while a demo plays (Load… does both, so it will happen):
        # the demo is stopped first, and puts nothing of its own back over
        # the session.
        assert win.start_demo()
        run(0.3)
        assert win.router.mode.name == "MOUSE_STRUM"
        assert win.open_file(session_path) is True and s.guide is None and win._demo is None
        win.engine._callback(out, 256, None, None)
        assert win.router.pitch_range == 12.0 and warned == []
        assert win.router.mode.name == "DUAL_ANALOG" and win.engine.synth_name == "bitstring", \
            "the demo's ending undid the session that was loaded"
        assert win.controls.synth_name() == "bitstring"
        # A file that is neither is taken for a session, which says so.
        with open(path, "w", encoding="utf-8") as f:
            f.write("[1, 2, 3]")
        assert win.open_file(path) is False and s.guide is None
        assert len(warned) == 1 and "session" in warned[0][0], warned
        assert win.open_file("") is False
        # The first steps give way to a demo that is asked for.
        win.start_first_steps()
        assert win.start_demo() and s.guide.stop_loud
        s.guide.skip()
        assert s.guide is None
        win.close()
    finally:
        sd.OutputStream = orig
        surfaces.time = real_time


def test_the_keys_stay_in_sight_under_the_strings():
    """The panel leads with one gesture, and under the strings it still
    names the keys that make it an instrument (the number keys, the chord
    keys, the key that stops the strings), as they are bound, in the
    fullest wording there is room for. With no room it is "F1 Controls"."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtGui, QtWidgets
        from synthet import app as app_module
        from synthet.input_router import Mode
        from synthet.keymap import KeyMap
        from synthet.surfaces import _keys_hint
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        full, short, least = _keys_hint(Mode.MOUSE_STRUM, KeyMap())
        assert full == ("1 2 3 4 5 6 pluck one string \u00b7 A S D F G H J K choose a chord \u00b7 "
                        "Space stops the strings \u00b7 F1 all controls")
        assert short == "1 2 3 4 5 6 pluck \u00b7 A S D F G H J K chords \u00b7 Space stops \u00b7 F1 controls"
        assert least == "F1  Controls"
        # The other modes name what their keys do: no chord keys where the
        # keyboard plucks, and only the stop where it does neither.
        bending = _keys_hint(Mode.MOUSE_PITCH, KeyMap())
        assert "pluck one string" in bending[0] and "chord" not in bending[0]
        tablet = _keys_hint(Mode.DUAL_ANALOG, KeyMap())
        assert tablet[0].startswith("Experimental: the tablet bends, the mouse strums")
        assert tablet[1] == "Experimental \u00b7 Space stops \u00b7 F1 controls"
        # The keys as they are bound: a moved key is the one named, and a
        # control with no key is left out.
        moved = KeyMap({"choke": "P", "pick_1": "Z"})
        assert _keys_hint(Mode.MOUSE_STRUM, moved)[1].startswith("Z 2 3 4 5 6 pluck")
        assert "P stops" in _keys_hint(Mode.MOUSE_STRUM, moved)[1]

        win = app_module.Main()
        s = win.surface
        metrics = QtGui.QFontMetrics(s.font())
        wide = metrics.horizontalAdvance
        assert s._keys_line(metrics, wide(full)) == full
        assert s._keys_line(metrics, wide(full) - 1) == short
        assert s._keys_line(metrics, wide(short) - 1) == least
        assert s._keys_line(metrics, 0) == least
        win.router.set_mode("MOUSE_PITCH")
        assert s._keys_line(metrics, 10 ** 6) == bending[0]
        win.close()
    finally:
        sd.OutputStream = orig


def test_playback_keeps_what_is_the_players():
    """Playing along with a demo or a file, the player's own doings stay
    theirs. What they choose while it plays (the chord, the mode, the
    synth) is what the app is left on when it ends, even if the list
    changed the same thing again after them. The envelope edits they could
    undo before a demo borrowed another synth can be undone after it. And
    Stop lets go of the strings the demo plucked last, not of a string the
    player has plucked since, whether the demo plucked it or a file's note
    was on it."""
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from PySide6.QtTest import QTest
        from synthet import app as app_module
        from synthet import surfaces
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        class Clock:
            now = 500.0
            def perf_counter(self): return self.now

        real_time = surfaces.time
        clock = surfaces.time = Clock()
        win = app_module.Main()
        win.resize(1100, 620)
        win.show()
        for _ in range(5):
            qapp.processEvents()
        s = win.surface
        s.rest_strips = False
        out = np.zeros((256, 2), dtype=np.float32)
        left, none = QtCore.Qt.LeftButton, QtCore.Qt.NoButton

        def run(seconds):
            for _ in range(int(round(seconds * 60))):
                clock.now += 1 / 60
                s._tick()
                win.engine._callback(out, 256, None, None)

        def press(x, y):
            s.mousePressEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseButtonPress, QtCore.QPointF(x, y), left, left,
                QtCore.Qt.NoModifier))
            s.mouseReleaseEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseButtonRelease, QtCore.QPointF(x, y), left, none,
                QtCore.Qt.NoModifier))

        def play(*steps):
            assert win.start_demo({"name": "A test", "steps": [list(step) for step in steps]})
            return s.guide

        def stop():
            s.grab()
            button = s._skip_rect
            press(button.center().x(), button.center().y())
            assert s.guide is None and win._demo is None

        # -- the chord: list, then player, then list again -------------------
        chords = (("key", "root_4", 0.2), ("wait", 1.0), ("key", "root_5", 0.2), ("wait", 3.0))
        win.router.set_mode("MOUSE_STRUM")
        QTest.keyClick(s, QtCore.Qt.Key_D)                 # before: the chord on E
        before = win.router._chord_root
        for ending in ("stopped", "run out"):
            play(*chords)
            run(0.5)
            assert win.router._chord_root == before + 1    # the list's first chord, on F
            QTest.keyClick(s, QtCore.Qt.Key_S)             # the player's: the chord on D
            QTest.keyClick(s, QtCore.Qt.Key_W)             # and minor
            assert win.router._chord_root == before - 2 and win.router.quality == "min"
            run(1.0)
            assert win.router._chord_root == before + 3, "the list's second chord did not come"
            if ending == "stopped":
                stop()
            else:
                run(4.0)
                assert s.guide is None
            assert (win.router._chord_root, win.router.quality) == (before - 2, "min"), \
                f"{ending}: the player's own chord was not what the app was left on"
            assert s._pitch_label == "D min"
            win.engine._callback(out, 256, None, None)
            QTest.keyClick(s, QtCore.Qt.Key_Q)             # back as it was, for the next round
            QTest.keyClick(s, QtCore.Qt.Key_D)
        # The player lets go of the chord (open strings) between two chords
        # of the list's: open strings is what the app is left on, and what
        # the readout says. (It went on saying the list's last chord.)
        play(*chords)
        run(0.5)
        QTest.keyClick(s, QtCore.Qt.Key_L)
        run(5.0)
        assert s.guide is None and win.router._chord_root is None
        assert s._pitch_label == "open strings", s._pitch_label
        QTest.keyClick(s, QtCore.Qt.Key_D)
        # With no chord key of the player's in between, it is the one from
        # before the demo, as ever.
        play(*chords)
        run(2.0)
        stop()
        assert (win.router._chord_root, win.router.quality) == (before, "maj")

        # -- the mode and the synth, the same way -----------------------------
        win.controls.mode.setCurrentIndex(win.controls.mode.findData("DUAL_ANALOG"))
        assert win.engine.synth_name == "modulokoto" and win.router.mode.name == "DUAL_ANALOG"
        play(("mode", "MOUSE_STRUM"), ("synth", "strings"), ("wait", 1.0),
             ("mode", "DUAL_ANALOG"), ("synth", "modulokoto"), ("wait", 2.0))
        run(0.5)
        assert win.router.mode.name == "MOUSE_STRUM" and win.engine.synth_name == "strings"
        win.controls.mode.setCurrentIndex(win.controls.mode.findData("MOUSE_PITCH"))
        win.controls.synths["bitstring"].click()
        run(1.0)
        assert win.router.mode.name == "DUAL_ANALOG" and win.engine.synth_name == "modulokoto"
        run(3.0)
        assert s.guide is None
        assert win.router.mode.name == "MOUSE_PITCH" and win.engine.synth_name == "bitstring", \
            "the player's own mode and synth were not what the app was left on"
        assert win.controls.synth_name() == "bitstring"
        assert win.controls.mode.currentData() == "MOUSE_PITCH"
        # The mode the demo has put the app in, picked in the list by the
        # player's own hand (the list tells of that even when nothing
        # changes): theirs from then, though the demo's list changes the
        # mode again afterwards.
        win.router.set_mode("MOUSE_PITCH")
        play(("mode", "MOUSE_STRUM"), ("wait", 1.0), ("mode", "DUAL_ANALOG"), ("wait", 1.0))
        run(0.3)
        assert win.router.mode.name == "MOUSE_STRUM"
        win.controls.mode.activated.emit(win.controls.mode.findData("MOUSE_STRUM"))
        run(3.0)
        assert s.guide is None and win.router.mode.name == "MOUSE_STRUM", win.router.mode.name
        win.router.set_mode("MOUSE_STRUM")
        # The synth the demo is on, clicked by the player: theirs from then.
        play(("synth", "strings"), ("wait", 1.0))
        run(0.3)
        win.controls.synths["strings"].click()
        run(2.0)
        assert s.guide is None and win.engine.synth_name == "strings"
        win.controls.synths["modulokoto"].click()
        win.router.set_mode("MOUSE_STRUM")

        # -- envelope undo, through a synth the demo borrows ------------------
        lane = win.engine.automation.lane("gain")
        win.envelope._remember("gain")
        lane.set_points([(0.0, 0.2), (4.0, 0.9), (8.0, 0.2)])
        assert len(win.envelope._undo) == 1
        play(("synth", "strings"), ("wait", 1.0), ("synth", "bitstring"), ("wait", 1.0))
        run(0.5)
        assert win.engine.synth_name == "strings" and win.envelope._undo == []
        run(3.0)
        assert s.guide is None and win.engine.synth_name == "modulokoto"
        assert win.envelope.undo() == "gain", "the undo step from before the demo was lost"
        assert win.envelope.redo() == "gain"
        # The list goes back to the player's synth by itself before it
        # ends: the undo steps are back from that moment (they were lost),
        # and a new edit made after that is the newest one to undo.
        assert win.envelope.undo() == "gain" and len(win.envelope._undo) == 0
        assert win.envelope.redo() == "gain" and len(win.envelope._undo) == 1
        play(("synth", "strings"), ("wait", 1.0), ("synth", "modulokoto"), ("wait", 2.0))
        run(0.5)
        assert win.engine.synth_name == "strings" and win.envelope._undo == []
        run(1.0)
        assert win.engine.synth_name == "modulokoto" and len(win.envelope._undo) == 1, \
            "back on the player's synth, their undo steps were not"
        win.envelope._remember("brightness")
        run(3.0)
        assert s.guide is None and win.engine.synth_name == "modulokoto"
        assert win.envelope.undo() == "brightness" and win.envelope.undo() == "gain"
        assert win.envelope.redo() == "gain"
        # A synth the player picks for themselves forgets them, as always.
        play(("synth", "strings"), ("wait", 1.0))
        run(0.3)
        win.controls.synths["bitstring"].click()
        run(2.0)
        assert s.guide is None and win.engine.synth_name == "bitstring"
        assert win.envelope.undo() is None
        win.controls.synths["modulokoto"].click()

        # -- Stop lets go of the demo's strings, not the player's -------------
        choked, let_go = [], []
        real_damp, real_release = win.engine.damp_all, win.engine.release_string
        win.engine.damp_all = lambda: (choked.append(1), real_damp())[1]
        win.engine.release_string = lambda string: (let_go.append(string), real_release(string))[1]
        rows = s._string_rows()
        play(("sweep", -0.5, 5.5, 0.3, 0.4), ("wait", 5.0))
        run(0.5)
        press(300, rows[2])                                # the player's pluck: theirs
        QTest.keyClick(s, QtCore.Qt.Key_5)
        stop()
        assert let_go == [0, 1, 3, 5] and choked == [], (let_go, choked)
        # The demo plucks a string again after the player: it is the demo's again.
        del let_go[:]
        play(("click", 2), ("wait", 1.0), ("click", 2), ("wait", 3.0))
        run(0.2)
        press(300, rows[2])
        run(1.0)
        stop()
        assert let_go == [2]
        # A choke of the player's while it plays: nothing of the demo's is ringing.
        del let_go[:]
        play(("sweep", -0.5, 5.5, 0.3, 0.4), ("wait", 5.0))
        run(0.5)
        QTest.keyClick(s, QtCore.Qt.Key_Space)
        stop()
        assert let_go == [] and choked == [1]
        # Run out, nothing is let go: its last notes ring as it left them.
        del let_go[:], choked[:]
        play(("sweep", -0.5, 5.5, 0.3, 0.4), ("wait", 0.5))
        run(2.5)
        assert s.guide is None and let_go == [] and choked == []

        # -- a file's notes: the player takes one of its strings --------------
        guide = play(("note", 61, 0.6, 1.0), ("note", 66, 0.6, 1.0), ("wait", 3.0))
        run(0.2)
        notes = guide.stage.notes
        mine, theirs = notes._string_of[61], notes._string_of[66]
        QTest.keyClick(s, getattr(QtCore.Qt, f"Key_{theirs + 1}"))   # the player plucks it
        run(1.2)                                           # both of the file's notes end
        assert let_go == [mine], "the file's note ending cut the player's string off"
        stop()
        assert let_go == [mine, mine] and choked == []
        del let_go[:]
        guide = play(("note", 61, 0.6, 4.0), ("note", 66, 0.6, 4.0), ("wait", 5.0))
        run(0.2)
        notes = guide.stage.notes
        mine, theirs = notes._string_of[61], notes._string_of[66]
        QTest.keyClick(s, getattr(QtCore.Qt, f"Key_{theirs + 1}"))
        stop()
        assert let_go == [mine], let_go
        # A key of the MIDI keyboard takes the string a file's note is on:
        # that string is the player's, and Stop leaves it alone. And the
        # other way round: a file's note on a string a key is holding, and
        # the key coming up does not cut the file's note off.
        from types import SimpleNamespace as Msg
        del let_go[:]
        guide = play(("note", 61, 0.6, 4.0), ("wait", 5.0))
        run(0.2)
        on_file = guide.stage.notes._string_of[61]
        win._on_midi(Msg(type="note_on", note=70, velocity=90))
        assert win.midi_notes._string_of[70] == on_file, "the test needs both on one string"
        stop()
        assert let_go == [], let_go
        win._on_midi(Msg(type="note_off", note=70, velocity=0))
        assert let_go == [on_file]
        del let_go[:]
        win._on_midi(Msg(type="note_on", note=72, velocity=90))
        held = win.midi_notes._string_of[72]
        guide = play(*[("note", 50 + n, 0.6, 3.0) for n in range(6)], ("wait", 4.0))
        run(0.2)
        assert held in guide.stage.notes._string_of.values()
        win._on_midi(Msg(type="note_off", note=72, velocity=0))
        assert let_go == [], "a key coming up cut off the file's note on its old string"
        stop()
        win.midi_notes.release_all()
        del let_go[:]

        # The first steps asked for while a demo plays: the demo is over
        # first, and what it had borrowed is back.
        win.controls.mode.setCurrentIndex(win.controls.mode.findData("MOUSE_PITCH"))
        guide = play(("mode", "MOUSE_STRUM"), ("synth", "strings"), ("wait", 5.0))
        run(0.3)
        assert win.engine.synth_name == "strings"
        win.start_first_steps()
        assert guide.done and win._demo is None and s.guide is not guide
        assert s.guide is not None and not s.guide.stop_loud
        assert win.engine.synth_name == "modulokoto" and win.router.mode.name == "MOUSE_PITCH"
        s.guide.skip()
        win.router.set_mode("MOUSE_STRUM")

        # In the first steps, a pluck made while muted made no sound, and
        # is not said to be one.
        win.start_first_steps()
        steps = s.guide
        win.controls.btnMute.setChecked(True)
        QTest.keyClick(s, QtCore.Qt.Key_2)
        for row in rows[:5]:
            s.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(300, row + 3), none, none,
                QtCore.Qt.NoModifier))
        win.controls.btnMute.setChecked(False)
        assert steps.step == "sweep" and steps._plucks == 0 and not steps._other
        assert s._guide_caption(steps) == "Move the mouse up and down across the strings."
        QTest.keyClick(s, QtCore.Qt.Key_2)
        assert s._guide_caption(steps).startswith("That is a sound.")
        steps.skip()

        win.engine.damp_all, win.engine.release_string = real_damp, real_release
        assert win.engine.faults == 0
        win.close()
    finally:
        sd.OutputStream = orig
        surfaces.time = real_time


def test_qt_binding_counts_references_correctly():
    """PySide6 6.12.0 on Python 3.10/3.11 loses a reference to None on every
    Qt call that returns nothing, and the app then crashes. The requirements
    keep that pair apart; this fails loudly if it gets installed anyway."""
    import sys
    import PySide6
    from PySide6 import QtGui, QtWidgets
    from synthet import app as app_module
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    where = f"PySide6 {PySide6.__version__} on Python {sys.version.split()[0]}"
    assert not app_module.qt_binding_is_broken(), f"{where} mis-counts references"
    # the same fault, seen from the calls the envelope editor makes most
    path = QtGui.QPainterPath()
    before = sys.getrefcount(None)
    for _ in range(200):
        path.lineTo(1.0, 2.0)
    assert before - sys.getrefcount(None) < 100, f"{where}: lineTo loses None"
    assert "{pyside}" in app_module.BROKEN_BINDING_HELP


def test_app_opens_without_an_audio_device():
    """With no output device the window still opens, says there is no sound,
    and switches off the two controls that need one."""
    class NoDevice:
        def __init__(self, *a, **k):
            raise sd.PortAudioError("Error querying device -1")

    orig = sd.OutputStream
    sd.OutputStream = NoDevice
    try:
        from PySide6 import QtWidgets
        from synthet import app as app_module
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = app_module.Main()
        win.show()
        for _ in range(5):
            qapp.processEvents()
        assert win.engine.audio_error and win.engine.stream is None
        assert win.controls.status.full_text.startswith("No sound")
        assert not win.fxbar.btnPlay.isEnabled() and not win.controls.btnRec.isEnabled()
        assert win.controls.btnMute.isEnabled() and win.fxbar.btnFx.isEnabled()
        # With no audio thread, a timer carries out what is queued: picking
        # a synth still changes the bank and shows that synth's lanes.
        from synthet.bitstring import BitStringSynth
        win.controls.synths["bitstring"].click()
        win.engine.run_pending()                     # what the timer calls
        assert isinstance(win.engine.synth, BitStringSynth)
        assert win.engine.param_targets["bits"] == BitStringSynth.DEFAULTS["bits"]
        assert win._idle_timer.isActive()
        win.close()
    finally:
        sd.OutputStream = orig


def test_the_ring_is_played_where_it_is_drawn():
    """With Ring ticked the strings are drawn as the circle of fifths. A
    mouse stroke across a side plucks every string of it, after fretting its
    chord; moving round the middle plucks nothing; Shift plays the relative
    minors; a guide shows the straight strings again; and the choice is
    remembered with the other view settings."""
    import math
    orig = sd.OutputStream
    sd.OutputStream = DummyStream
    try:
        from PySide6 import QtWidgets, QtCore, QtGui
        from synthet import app as app_module
        qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = app_module.Main()
        win.resize(900, 640)
        win.show()
        for _ in range(5):
            qapp.processEvents()
        s, router = win.surface, win.router
        assert not s.ring and not win.controls.ring.isChecked(), "the ring is a choice"
        win.controls.ring.setChecked(True)
        assert s.ring and router.ring_in_use and s._ring_active()
        assert s.rest_width() == 0

        plucked, chords = [], []
        real_pluck, real_chord = win.engine.pluck, win.engine.set_chord

        def fret(root, quality="maj", ring_out=False):
            chords.append((root % 12, quality))

        win.engine.pluck = lambda string, velocity=1.0, **kw: plucked.append(string)
        win.engine.set_chord = fret

        def move(x, y, mods=QtCore.Qt.NoModifier):
            s.mouseMoveEvent(QtGui.QMouseEvent(
                QtCore.QEvent.MouseMove, QtCore.QPointF(x, y),
                QtCore.Qt.NoButton, QtCore.Qt.NoButton, mods))

        layout = s.ring_layout()
        assert layout.r_out * 2 <= min(s.width(), s.height()), "the ring fits the panel"

        def stroke(panel, mods=QtCore.Qt.NoModifier):
            P = layout.panels[panel]
            plucked.clear(); chords.clear()
            s._last["mouse"] = None
            for k in range(13):
                rr = layout.r_in * 0.6 + (layout.r_out + 8 - layout.r_in * 0.6) * k / 12
                move(layout.cx + rr * P.nx, layout.cy + rr * P.ny, mods)
            return list(plucked), list(chords)

        got, fretted = stroke(0)
        assert got == list(range(6)) and fretted == [(0, "maj")], (got, fretted)
        got, fretted = stroke(1)                 # G, the next side clockwise
        assert got == list(range(6)) and fretted == [(7, "maj")]
        got, fretted = stroke(1, QtCore.Qt.ShiftModifier)
        assert fretted == [(4, "min")] and len(got) == 6, "Shift: G's relative minor, Em"
        assert not router.snarl_is_by_hand, "in the ring Shift does not snarl"
        move(layout.cx, layout.cy)               # Shift up again

        # Caps Lock takes the snarl into the player's hands, and leaves it
        # there until pressed again; Shift still plays the minors meanwhile.
        def caps():
            for kind in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease):
                ev = QtGui.QKeyEvent(kind, QtCore.Qt.Key_CapsLock, QtCore.Qt.NoModifier)
                (s.keyPressEvent if kind == QtCore.QEvent.KeyPress else s.keyReleaseEvent)(ev)

        caps()
        assert router.snarl_is_by_hand
        s._tick()                                # nothing on the timer undoes it
        assert router.snarl_is_by_hand
        got, fretted = stroke(0, QtCore.Qt.ShiftModifier)
        assert fretted == [(9, "min")] and router.snarl_is_by_hand
        move(layout.cx, layout.cy)
        assert router.snarl_is_by_hand
        caps()
        assert not router.snarl_is_by_hand
        # Where the system says how Caps Lock is set, that is what counts.
        s.caps_lock_state = lambda: True
        s._tick()
        assert router.snarl_is_by_hand
        s.caps_lock_state = lambda: False
        s._tick()
        assert not router.snarl_is_by_hand
        s.caps_lock_state = lambda: None

        # Round the middle, past every side: nothing.
        plucked.clear(); s._last["mouse"] = None
        for k in range(49):
            a = k * 2 * math.pi / 48
            move(layout.cx + layout.r_in * 0.6 * math.cos(a),
                 layout.cy + layout.r_in * 0.6 * math.sin(a))
        assert plucked == [], "the middle of the ring is free to move through"

        # A click on a string plucks it, and frets its side's chord.
        x0, y0, x1, y1 = layout.panels[3].strings[4]          # A, string 5
        at = QtCore.QPointF((x0 + x1) / 2, (y0 + y1) / 2)
        plucked.clear(); chords.clear()
        s.mousePressEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonPress, at,
            QtCore.Qt.LeftButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier))
        s.mouseReleaseEvent(QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonRelease, at,
            QtCore.Qt.LeftButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier))
        assert plucked == [4] and chords == [(9, "maj")]
        assert router.ring_panel == 3

        # It draws without trouble.
        s.repaint(); qapp.processEvents()
        s.grab()

        # Where the mouse bends the pitch there is no ring.
        router.set_mode("MOUSE_PITCH")
        assert not s._ring_active()
        router.set_mode("MOUSE_STRUM")

        # A guide (the first steps, a demo) points at straight strings, so
        # they are shown while it is up.
        class Guide:
            done = False
            def lit(self): return {}
        s.guide = Guide()
        assert not s._ring_active() and router.ring_in_use
        # Shift then does what it does on the straight strings, as shown.
        move(layout.cx, layout.cy, QtCore.Qt.ShiftModifier)
        assert router.snarl_is_by_hand and not router.relative_minor
        move(layout.cx, layout.cy)
        assert not router.snarl_is_by_hand
        s.guide = None
        assert s._ring_active()

        win.engine.pluck, win.engine.set_chord = real_pluck, real_chord

        # Remembered with the view settings.
        prefs = QtCore.QSettings(QtCore.QSettings.IniFormat, QtCore.QSettings.UserScope,
                                 "synthet-adc-tests", "ring")
        prefs.clear()
        win.prefs = prefs
        win.controls.ring.setChecked(False)
        assert prefs.value("view/ring") in (False, "false")
        win.controls.ring.setChecked(True)
        assert prefs.value("view/ring") in (True, "true")
        prefs.clear()
        win.prefs = None
        win.close()
    finally:
        sd.OutputStream = orig


if __name__ == "__main__":
    test_qt_binding_counts_references_correctly()    # first: the rest would crash
    print("test_qt_binding_counts_references_correctly: OK")
    test_app_constructs_and_wires()
    print("test_app_constructs_and_wires: OK")
    test_wrapped_bars_leave_the_instrument_playable()
    print("test_wrapped_bars_leave_the_instrument_playable: OK")
    test_app_opens_without_an_audio_device()
    print("test_app_opens_without_an_audio_device: OK")
    test_takes_and_sessions_are_not_lost()
    print("test_takes_and_sessions_are_not_lost: OK")
    test_strings_pluck_where_they_are_drawn()
    print("test_strings_pluck_where_they_are_drawn: OK")
    test_markers_and_gestures_mean_what_they_show()
    print("test_markers_and_gestures_mean_what_they_show: OK")
    test_keys_always_reach_the_instrument()
    print("test_keys_always_reach_the_instrument: OK")
    test_an_unsaved_take_is_never_dropped_without_asking()
    print("test_an_unsaved_take_is_never_dropped_without_asking: OK")
    test_strings_are_plucked_on_the_way_in_and_drags_end_where_they_end()
    print("test_strings_are_plucked_on_the_way_in_and_drags_end_where_they_end: OK")
    test_saved_keys_are_checked_against_what_qt_calls_them()
    print("test_saved_keys_are_checked_against_what_qt_calls_them: OK")
    test_the_app_says_which_sound_it_got()
    print("test_the_app_says_which_sound_it_got: OK")
    test_the_self_test_notices_a_bank_that_makes_no_sound()
    print("test_the_self_test_notices_a_bank_that_makes_no_sound: OK")
    test_a_newcomers_first_moves_are_heard()
    print("test_a_newcomers_first_moves_are_heard: OK")
    test_first_steps_walk_a_newcomer_to_a_sound()
    print("test_first_steps_walk_a_newcomer_to_a_sound: OK")
    test_the_app_plays_a_demo_of_itself()
    print("test_the_app_plays_a_demo_of_itself: OK")
    test_the_keys_stay_in_sight_under_the_strings()
    print("test_the_keys_stay_in_sight_under_the_strings: OK")
    test_playback_keeps_what_is_the_players()
    print("test_playback_keeps_what_is_the_players: OK")
    test_the_ring_is_played_where_it_is_drawn()
    print("test_the_ring_is_played_where_it_is_drawn: OK")
