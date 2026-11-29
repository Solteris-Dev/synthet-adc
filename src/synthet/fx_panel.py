# fx_panel.py
"""The FX panel: live controls for the built-in effects, one tab each.

Unlike Settings and Tuning it is not modal: it stays open beside the main
window so the sound can be tuned by ear while playing. Its controls take no
keyboard focus and the panel passes key presses on to the play surface, so
the playing keys keep working while it is in front.

Each effect has an Amount, which is the resting value of its envelope lane
(`drive`, `reverb`), and its own settings below that.
"""
import math

from PySide6 import QtCore, QtWidgets

from .appearance import INSTRUMENT_STYLE

from . import overdrive as drive_fx
from . import reverb as reverb_fx

STEPS = 1000                        # slider resolution


def to_slider(spec, value, log=False):
    """A setting's value -> slider position. `spec` is its PARAMS entry."""
    _d, lo, hi = spec[:3]
    if log:
        frac = math.log(value / lo) / math.log(hi / lo)
    else:
        frac = (value - lo) / (hi - lo)
    return int(round(min(1.0, max(0.0, frac)) * STEPS))


def from_slider(spec, position, log=False):
    _d, lo, hi = spec[:3]
    frac = position / STEPS
    if log:
        return lo * (hi / lo) ** frac
    return lo + (hi - lo) * frac


def readout(spec, value):
    unit = spec[3]
    if unit in ("ms", "Hz"):
        return f"{value:.0f} {unit}"
    if unit == "dB":
        return f"{value:+.1f} dB"
    if unit == "s":
        return f"{value:.2f} s"
    return f"{value:.2f}{unit}"


class EffectTab(QtWidgets.QWidget):
    """Controls for one effect: an optional on/off switch, the Amount (its
    lane's resting value), a slider per setting, and a Defaults button."""

    def __init__(self, engine, lane, params, defaults, get_params, set_param,
                 set_params, log_scaled=(), amount_tip="", switch=None, note=None,
                 parent=None):
        super().__init__(parent)
        self.engine = engine
        self.lane = lane
        self.params = params
        self.defaults = defaults
        self.get_params, self.set_param, self.set_params = get_params, set_param, set_params
        self.log_scaled = tuple(log_scaled)
        self.switch = switch            # (getter, setter) of an on/off flag, or None
        self.note_text = note           # callable -> text shown under the title

        form = QtWidgets.QFormLayout(self)
        form.setSpacing(8)

        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        self.note.setProperty("quiet", True)
        if note is not None:
            form.addRow(self.note)

        self.on = None
        if switch is not None:
            self.on = QtWidgets.QCheckBox("On")
            self.on.setFocusPolicy(QtCore.Qt.NoFocus)
            self.on.toggled.connect(switch[1])
            form.addRow("", self.on)

        self.amount, self.amount_value = self._slider_row(form, "Amount", amount_tip)
        self.amount.valueChanged.connect(self._on_amount)

        self.sliders, self.values = {}, {}
        for name, spec in params.items():
            slider, value = self._slider_row(form, spec[4], spec[5])
            slider.valueChanged.connect(lambda pos, n=name: self._on_slider(n, pos))
            self.sliders[name], self.values[name] = slider, value

        self.btnReset = QtWidgets.QPushButton("Defaults")
        self.btnReset.setFocusPolicy(QtCore.Qt.NoFocus)
        self.btnReset.setToolTip("Put this effect's settings back (not its Amount)")
        self.btnReset.clicked.connect(self._on_reset)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.btnReset)
        row.addStretch(1)
        form.addRow(row)
        self.refresh()

    def _slider_row(self, form, label, tip):
        slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        slider.setRange(0, STEPS)
        slider.setFocusPolicy(QtCore.Qt.NoFocus)
        slider.setToolTip(tip)
        value = QtWidgets.QLabel("")
        value.setMinimumWidth(64)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(slider, stretch=1)
        row.addWidget(value)
        form.addRow(label, row)
        form.labelForField(row).setToolTip(tip)
        return slider, value

    # -- engine -> tab ----------------------------------------------------
    def refresh(self):
        """Show the engine's current settings (after a session load or reset)."""
        current = self.get_params()
        for name, slider in self.sliders.items():
            slider.blockSignals(True)
            slider.setValue(to_slider(self.params[name], current[name],
                                      name in self.log_scaled))
            slider.blockSignals(False)
            self.values[name].setText(readout(self.params[name], current[name]))
        if self.on is not None:
            self.on.blockSignals(True)
            self.on.setChecked(bool(self.switch[0]()))
            self.on.blockSignals(False)
        self.poll()

    def poll(self):
        # The amount can change under us (synth switch, a playing lane).
        if not self.amount.isSliderDown():
            amount = float(self.engine.param_targets.get(self.lane, 0.0))
            self.amount.blockSignals(True)
            self.amount.setValue(int(round(amount * STEPS)))
            self.amount.blockSignals(False)
            self.amount_value.setText(f"{amount * 100:.0f}%")
        if self.note_text is not None:
            self.note.setText(self.note_text())

    # -- tab -> engine ----------------------------------------------------
    def _on_amount(self, position):
        self.engine.set_lane_rest(self.lane, position / STEPS)
        self.amount_value.setText(f"{position / STEPS * 100:.0f}%")

    def _on_slider(self, name, position):
        value = from_slider(self.params[name], position, name in self.log_scaled)
        self.set_param(name, value)
        self.values[name].setText(readout(self.params[name], self.get_params()[name]))

    def _on_reset(self):
        self.set_params(self.defaults)
        self.refresh()


class FxPanel(QtWidgets.QDialog):
    def __init__(self, engine, key_target=None, parent=None, fixed_keys=None):
        """`key_target` gets the playing keys while this window is in front.
        `fixed_keys(event)` carries out a fixed control (Esc to mute, undo,
        redo, F1) and returns True if the event was one: this is a window of
        its own, so the main window's shortcuts do not reach it."""
        super().__init__(parent)
        self.engine = engine
        self.key_target = key_target
        self.fixed_keys = fixed_keys
        self.setWindowTitle("synthet-adc · FX")
        self.setStyleSheet(INSTRUMENT_STYLE)
        self.setMinimumWidth(440)
        lay = QtWidgets.QVBoxLayout(self)

        amount_tip = ("How much of this effect is used. It is the resting value "
                      "of the effect's envelope lane: a lane you have drawn "
                      "overrides it while Play is on. Each synth keeps its own.")
        self.overdrive = EffectTab(
            engine, "drive", drive_fx.PARAMS, drive_fx.DEFAULTS,
            lambda: engine.drive_params, engine.set_drive_param, engine.set_drive_params,
            log_scaled=("tone", "low_cut"), amount_tip=amount_tip,
            note=self._overdrive_note)
        self.reverb = EffectTab(
            engine, "reverb", reverb_fx.PARAMS, reverb_fx.DEFAULTS,
            lambda: engine.reverb_params, engine.set_reverb_param, engine.set_reverb_params,
            log_scaled=("decay", "low_cut"), amount_tip=amount_tip,
            switch=(lambda: engine.reverb_on, engine.set_reverb_enabled))

        # In the order the sound passes through them.
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setFocusPolicy(QtCore.Qt.NoFocus)
        self.tabs.addTab(self.overdrive, "Overdrive")
        self.tabs.addTab(self.reverb, "Reverb")
        self.tabs.setCurrentWidget(self.reverb)
        lay.addWidget(self.tabs)

        self.dropouts = QtWidgets.QLabel("")
        self.dropouts.setProperty("quiet", True)
        self.dropouts.setToolTip("Times the sound card ran out of audio because "
                                 "the computer was too slow to keep up. If this "
                                 "climbs while you play, please report it.\n"
                                 "Then: the sound system in use, the device the "
                                 "sound goes to, and how long after a pluck its "
                                 "sound comes out.")
        btns = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        btns.rejected.connect(self.close)
        btns.accepted.connect(self.close)
        for b in btns.buttons():
            b.setFocusPolicy(QtCore.Qt.NoFocus)
        foot = QtWidgets.QHBoxLayout()
        foot.addWidget(self.dropouts, stretch=1)
        foot.addWidget(btns)
        lay.addLayout(foot)

        self._poll()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(300)

    def _overdrive_note(self):
        if self.engine.overdrive_available():
            return "Runs on the strings synth only."
        return (f"Runs on the strings synth only. The {self.engine.synth_name} "
                "synth is selected, so the overdrive is off.")

    def refresh(self):
        self.overdrive.refresh()
        self.reverb.refresh()
        self._poll()

    def _poll(self):
        self.overdrive.poll()
        self.reverb.poll()
        text = f"Audio dropouts this run: {self.engine.underruns}"
        if self.engine.stream is not None:     # which sound system, and how late it is
            system = self.engine.audio_system or "sound"
            delay = self.engine.latency
            device = self.engine.audio_device
            text += (f" · {system}" + (f", {device}" if device else "")
                     + (f", {delay * 1000:.0f} ms" if delay else ""))
        if self.engine.faults:             # blocks that could not be made at all
            text += f" · errors: {self.engine.faults} ({self.engine.last_fault})"
        self.dropouts.setText(text)

    # -- keys: keep the instrument playable while this window is in front --
    def keyPressEvent(self, ev):
        # Esc is the kill switch here as everywhere else. (A dialog would
        # otherwise close on Esc, and the sound would go on.)
        if self.fixed_keys is not None and self.fixed_keys(ev):
            return
        if ev.key() == QtCore.Qt.Key_Escape or self.key_target is None:
            return super().keyPressEvent(ev)
        self.key_target.keyPressEvent(ev)

    def keyReleaseEvent(self, ev):
        if self.key_target is None:
            return super().keyReleaseEvent(ev)
        self.key_target.keyReleaseEvent(ev)
