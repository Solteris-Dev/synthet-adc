# settings.py
"""The Settings window — a home for preferences, and for Help.

Deliberately small and live-applying: each control writes straight to the
router (or engine) so changes are audible immediately, no OK/Apply round-trip.
It is in tabs, one for each kind of thing, so that a new kind (the sound
device and the MIDI ports; where files are kept) gets a tab of its own and
not a longer list. A tab is only there when it has something on it.
"""
from PySide6 import QtCore, QtGui, QtWidgets

from .about import AboutDialog, REPO_URL
from .appearance import INSTRUMENT_STYLE
from .input_router import PITCH_RANGE_LIMITS

# Where "Report a problem" goes.
REPORT_URL = REPO_URL + "/issues"


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, router, parent=None, on_controls=None, surface=None,
                 envelope=None, on_change=None, midi=None, on_first_steps=None,
                 details=None, open_url=None, on_demo=None, on_file=None):
        """`on_controls`, if given, is called by a "Controls…" button: the
        app passes what opens the list of controls. `surface` and `envelope`
        are the two panels whose on-screen text can be switched off here;
        `on_change` is called after any such switch, so the app can save it.
        `midi`, if given, has `midi_plays` and `set_midi_plays(on)`: what the
        notes of a MIDI keyboard do (the app saves that choice itself).

        For the Help tab: `on_first_steps` starts the first steps again (the
        window closes, since they happen on the strings); `on_demo` plays
        the demo the app comes with (the window closes for that too; a MIDI
        file is played from Load…, in the main window); `details` returns
        a line about this copy of the app and its sound, for a report;
        `open_url` opens a web page (the browser, unless a test says
        otherwise)."""
        super().__init__(parent)
        self.router = router
        self._details = details
        self._open_url = open_url or QtGui.QDesktopServices.openUrl
        self._on_first_steps = on_first_steps
        self._on_demo = on_demo
        self._on_file = on_file
        self.setWindowTitle("synthet-adc · Settings")
        self.setMinimumWidth(400)
        self.setStyleSheet(INSTRUMENT_STYLE)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)
        self.tabs = QtWidgets.QTabWidget()
        outer.addWidget(self.tabs)

        def page(title):
            """A new tab holding a form; returns the form."""
            holder = QtWidgets.QWidget()
            form = QtWidgets.QFormLayout(holder)
            form.setContentsMargins(12, 12, 12, 12)
            form.setSpacing(10)
            self.tabs.addTab(holder, title)
            return form

        # === Playing ========================================================
        form = page("Playing")

        # --- Mouse strum: hover vs. click ---------------------------------
        self.hover = QtWidgets.QCheckBox("Strum on hover")
        self.hover.setToolTip(
            "Mouse strums: sweep the cursor across the strings to strum.\n"
            "Off = hold the left button and drag to strum (click-strum).")
        self.hover.setChecked(bool(router.hover_strum))
        self.hover.toggled.connect(self._set_hover)
        form.addRow("Mouse strum", self.hover)

        # --- Pitch bend range ---------------------------------------------
        self.bend = QtWidgets.QSpinBox()
        self.bend.setRange(*(int(limit) for limit in PITCH_RANGE_LIMITS))
        self.bend.setSuffix(" semitones")
        self.bend.setValue(int(round(router.pitch_range)))
        self.bend.setToolTip("MOUSE_PITCH: how many semitones span the full "
                             "width of the surface (also sets the marker grid).")
        self.bend.valueChanged.connect(self._set_bend)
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

        # === On screen: what is written on the panels ========================
        self.view = {}                   # name -> its checkbox
        self._view_targets = {}          # name -> (panel, attribute)
        self._on_change = on_change
        rows = []
        if surface is not None:
            rows += [
                ("readout", surface, "show_readout", "Mode and pitch readout",
                 "The mode's name and the current chord or bend, above the strings"),
                ("hints", surface, "show_hints", "How-to-play line",
                 "The line under the strings naming the keys for this mode"),
                ("strong_flicker", surface, "strong_flicker", "Stronger snarl flicker",
                 "While the Modulo Koto snarls the strings panel pulses between two "
                 "dark reds.\nThis makes the two further apart. It stays slow, and "
                 "within the usual limits for flashing light.")]
        if envelope is not None:
            rows.append(("envelope_help", envelope, "show_help", "Envelope help line",
                         "The line in the envelope editor on how to draw, move and undo"))
        if rows:
            form = page("On screen")
            for name, target, attribute, text, tip in rows:
                box = QtWidgets.QCheckBox(text)
                box.setToolTip(tip)
                box.setChecked(bool(getattr(target, attribute)))
                box.setProperty("view", name)
                box.toggled.connect(self._switch_view)
                form.addRow(box)
                self.view[name] = box
                self._view_targets[name] = (target, attribute)

        # === Help ============================================================
        form = page("Help")
        self.btnFirstSteps = None
        if on_first_steps is not None:
            self.btnFirstSteps = QtWidgets.QPushButton("Show the first steps again")
            self.btnFirstSteps.setToolTip(
                "A few steps on the strings panel: sweep, click, a key, a chord, "
                "stop.\nThis window closes, since they happen on the strings.")
            self.btnFirstSteps.clicked.connect(self._first_steps)
            form.addRow("First steps", self.btnFirstSteps)
        self.btnDemo = None
        if on_demo is not None:
            self.btnDemo = QtWidgets.QPushButton("Play the demo")
            self.btnDemo.setToolTip(
                "The app plays by itself for under a minute, to show how the strings,\n"
                "the number keys and the chord keys work. You can play along; the\n"
                "Stop button on the strings panel ends it.\n"
                "This window closes, since it happens on the strings.")
            self.btnDemo.clicked.connect(self._demo)
            form.addRow("Demo", self.btnDemo)
        self.btnFile = None
        if on_file is not None:
            self.btnFile = QtWidgets.QPushButton("Play a MIDI file…")
            self.btnFile.setToolTip(
                "Pick a MIDI file (.mid) and the strings play it, six notes at a time,\n"
                "with the sound you have chosen. You can play along; the Stop button\n"
                "on the strings panel ends it.\n"
                "The same as Load… in the main window, which plays one too.")
            self.btnFile.clicked.connect(self._file)
            form.addRow("Your own music", self.btnFile)
        self.btnControls = None
        if on_controls is not None:
            self.btnControls = QtWidgets.QPushButton("All controls…")
            self.btnControls.setToolTip("Every control, and where to change the keys (F1)")
            self.btnControls.clicked.connect(on_controls)
            form.addRow("Controls", self.btnControls)
        self.btnReport = QtWidgets.QPushButton("Report a problem…")
        self.btnReport.setToolTip("Opens the project's issues page in your browser:\n"
                                  + REPORT_URL)
        self.btnReport.clicked.connect(self._report)
        self.btnCopy = None
        report = QtWidgets.QHBoxLayout()
        report.addWidget(self.btnReport)
        if details is not None:
            self.btnCopy = QtWidgets.QPushButton("Copy details")
            self.btnCopy.setToolTip("Copies this line, to paste into a report:\n" + details())
            self.btnCopy.clicked.connect(self._copy_details)
            report.addWidget(self.btnCopy)
        report.addStretch(1)
        form.addRow("Something wrong?", report)
        self.btnAbout = QtWidgets.QPushButton("About…")
        self.btnAbout.clicked.connect(self._about)
        form.addRow("This app", self.btnAbout)

        foot = QtWidgets.QHBoxLayout()
        note = QtWidgets.QLabel("Changes apply live.")
        note.setProperty("quiet", True)
        foot.addWidget(note)
        foot.addStretch(1)
        close = QtWidgets.QPushButton("Close")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        foot.addWidget(close)
        outer.addLayout(foot)

    # -- slots (methods, not lambdas: a lambda that names the window keeps
    #    it alive for as long as the program runs) -------------------------
    def _set_hover(self, on):
        self.router.hover_strum = bool(on)

    def _set_bend(self, semitones):
        self.router.pitch_range = float(semitones)

    def _switch_view(self, on):
        name = self.sender().property("view")
        target, attribute = self._view_targets[name]
        setattr(target, attribute, bool(on))
        target.update()
        if self._on_change is not None:
            self._on_change()

    def _first_steps(self):
        self.accept()
        self._on_first_steps()

    def _demo(self):
        self.accept()
        self._on_demo()

    def _file(self):
        self.accept()
        self._on_file()

    def _report(self):
        self._open_url(QtCore.QUrl(REPORT_URL))

    def _copy_details(self):
        QtWidgets.QApplication.clipboard().setText(self._details())

    def _about(self):
        AboutDialog(self).exec()
