# settings.py
"""The Settings panel — a home for input/behaviour preferences.

Deliberately small and live-applying: each control writes straight to the
router (or engine) so changes are audible immediately, no OK/Apply round-trip.
Add new rows here as more toggles earn their place.
"""
from PySide6 import QtWidgets

from .about import AboutDialog
from .input_router import PITCH_RANGE_LIMITS


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, router, parent=None, on_controls=None, surface=None,
                 envelope=None, on_change=None, midi=None):
        """`on_controls`, if given, is called by a "Controls…" button: the
        app passes what opens the list of controls. `surface` and `envelope`
        are the two panels whose on-screen text can be switched off here;
        `on_change` is called after any such switch, so the app can save it.
        `midi`, if given, has `midi_plays` and `set_midi_plays(on)`: what the
        notes of a MIDI keyboard do (the app saves that choice itself)."""
        super().__init__(parent)
        self.router = router
        self.setWindowTitle("synthet-adc · Settings")
        self.setMinimumWidth(360)

        form = QtWidgets.QFormLayout(self)
        form.setSpacing(10)

        # --- Mouse strum: hover vs. click ---------------------------------
        self.hover = QtWidgets.QCheckBox("Strum on hover")
        self.hover.setToolTip(
            "MOUSE_STRUM: sweep the cursor across the strings to strum.\n"
            "Off = hold the left button and drag to strum (click-strum).")
        self.hover.setChecked(bool(router.hover_strum))
        self.hover.toggled.connect(lambda v: setattr(self.router, "hover_strum", bool(v)))
        form.addRow("Mouse strum", self.hover)

        # --- Pitch bend range ---------------------------------------------
        self.bend = QtWidgets.QSpinBox()
        self.bend.setRange(*(int(limit) for limit in PITCH_RANGE_LIMITS))
        self.bend.setSuffix(" semitones")
        self.bend.setValue(int(round(router.pitch_range)))
        self.bend.setToolTip("MOUSE_PITCH: how many semitones span the full "
                             "width of the surface (also sets the marker grid).")
        self.bend.valueChanged.connect(lambda v: setattr(self.router, "pitch_range", float(v)))
        form.addRow("Pitch bend range", self.bend)

        # --- What a MIDI keyboard's notes do -------------------------------
        self.midi_plays = None
        if midi is not None:
            self.midi_plays = QtWidgets.QCheckBox("Notes play the strings")
            self.midi_plays.setToolTip(
                "On: each note plucks a string at that pitch, six at a time. Letting\n"
                "a key go damps its string; the sustain pedal holds; the pitch wheel\n"
                "bends. Only a very hard key bursts or starts a snarl on the Modulo Koto.\n"
                "Off: a note switches the input mode, as it used to.\n"
                "Controller 80 steps through the modes either way.")
            self.midi_plays.setChecked(bool(midi.midi_plays))
            self.midi_plays.toggled.connect(midi.set_midi_plays)
            form.addRow("MIDI keyboard", self.midi_plays)

        # --- What is written on the panels --------------------------------
        self.view = {}                   # name -> its checkbox

        def view_row(name, target, attribute, text, tip):
            box = QtWidgets.QCheckBox(text)
            box.setToolTip(tip)
            box.setChecked(bool(getattr(target, attribute)))

            def switch(on):
                setattr(target, attribute, bool(on))
                target.update()
                if on_change is not None:
                    on_change()

            box.toggled.connect(switch)
            form.addRow("On screen" if not self.view else "", box)
            self.view[name] = box

        if surface is not None:
            view_row("readout", surface, "show_readout", "Mode and pitch readout",
                     "The mode's name and the current chord or bend, above the strings")
            view_row("hints", surface, "show_hints", "How-to-play line",
                     "The line under the strings naming the keys for this mode")
            view_row("strong_flicker", surface, "strong_flicker", "Stronger snarl flicker",
                     "While the Modulo Koto snarls the strings panel pulses between two "
                     "dark reds.\nThis makes the two further apart. It stays slow, and "
                     "within the usual limits for flashing light.")
        if envelope is not None:
            view_row("envelope_help", envelope, "show_help", "Envelope help line",
                     "The line in the envelope editor on how to draw, move and undo")

        note = QtWidgets.QLabel("Changes apply live.")
        note.setStyleSheet("color:#8a8a96; font-style:italic;")
        form.addRow("", note)

        btns = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        self.btnControls = None
        if on_controls is not None:
            self.btnControls = btns.addButton(
                "Controls…", QtWidgets.QDialogButtonBox.ActionRole)
            self.btnControls.setToolTip("Every control, and where to change the keys (F1)")
            self.btnControls.clicked.connect(on_controls)
        self.btnAbout = btns.addButton("About…", QtWidgets.QDialogButtonBox.HelpRole)
        self.btnAbout.clicked.connect(lambda: AboutDialog(self).exec())
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.accept)
        form.addRow(btns)
