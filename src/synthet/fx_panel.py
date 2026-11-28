# fx_panel.py
"""The Reverb panel: live controls for the built-in reverb (reverb.py).

Unlike Settings and Tuning it is not modal: it stays open beside the main
window so the sound can be tuned by ear while playing. Its sliders take no
keyboard focus and the panel passes key presses on to the play surface, so
the playing keys keep working while it is in front.
"""
import math

from PySide6 import QtCore, QtWidgets

from . import reverb as reverb_fx

STEPS = 1000                       # slider resolution
LOG_SCALED = ("decay", "low_cut")   # these feel right on a logarithmic slider


def to_slider(name, value):
    _d, lo, hi = reverb_fx.PARAMS[name][:3]
    if name in LOG_SCALED:
        frac = math.log(value / lo) / math.log(hi / lo)
    else:
        frac = (value - lo) / (hi - lo)
    return int(round(min(1.0, max(0.0, frac)) * STEPS))


def from_slider(name, position):
    _d, lo, hi = reverb_fx.PARAMS[name][:3]
    frac = position / STEPS
    if name in LOG_SCALED:
        return lo * (hi / lo) ** frac
    return lo + (hi - lo) * frac


def readout(name, value):
    unit = reverb_fx.PARAMS[name][3]
    if unit in ("ms", "Hz"):
        return f"{value:.0f} {unit}"
    if unit == "dB":
        return f"{value:+.1f} dB"
    if unit == "s":
        return f"{value:.2f} s"
    return f"{value:.2f}{unit}"


class ReverbPanel(QtWidgets.QDialog):
    def __init__(self, engine, key_target=None, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.key_target = key_target
        self.setWindowTitle("synthet-adc · Reverb")
        self.setMinimumWidth(420)

        form = QtWidgets.QFormLayout(self)
        form.setSpacing(8)

        self.on = QtWidgets.QCheckBox("Reverb on")
        self.on.setFocusPolicy(QtCore.Qt.NoFocus)
        self.on.setChecked(bool(engine.reverb_on))
        self.on.toggled.connect(engine.set_reverb_enabled)
        form.addRow("", self.on)

        # How much reverb: the resting value of the `reverb` envelope lane.
        self.amount, self.amount_value = self._slider_row(
            form, "Amount",
            "How much reverb is mixed in. This is the reverb envelope lane's "
            "resting value: a lane you have drawn overrides it while Play is "
            "on, and changing the synth sets it to that synth's default.")
        self.amount.valueChanged.connect(self._on_amount)

        self.sliders, self.values = {}, {}
        for name, spec in reverb_fx.PARAMS.items():
            slider, value = self._slider_row(form, spec[4], spec[5])
            slider.valueChanged.connect(lambda pos, n=name: self._on_slider(n, pos))
            self.sliders[name], self.values[name] = slider, value

        self.dropouts = QtWidgets.QLabel("")
        self.dropouts.setStyleSheet("color:#8a8a96;")
        self.dropouts.setToolTip("Times the sound card ran out of audio because "
                                 "the computer was too slow to keep up. If this "
                                 "climbs while you play, please report it.")
        form.addRow("", self.dropouts)

        btns = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        self.btnReset = btns.addButton("Defaults", QtWidgets.QDialogButtonBox.ResetRole)
        self.btnReset.clicked.connect(self._on_reset)
        btns.rejected.connect(self.close)
        btns.accepted.connect(self.close)
        for b in btns.buttons():
            b.setFocusPolicy(QtCore.Qt.NoFocus)
        form.addRow(btns)

        self.refresh()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(300)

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

    # -- engine -> panel ---------------------------------------------------
    def refresh(self):
        """Show the engine's current settings (after a session load or reset)."""
        for name, slider in self.sliders.items():
            value = self.engine.reverb_params[name]
            slider.blockSignals(True)
            slider.setValue(to_slider(name, value))
            slider.blockSignals(False)
            self.values[name].setText(readout(name, value))
        self.on.blockSignals(True)
        self.on.setChecked(bool(self.engine.reverb_on))
        self.on.blockSignals(False)
        self._poll()

    def _poll(self):
        # The amount can change under us (synth switch, a playing lane).
        if not self.amount.isSliderDown():
            amount = float(self.engine.param_targets.get("reverb", 0.0))
            self.amount.blockSignals(True)
            self.amount.setValue(int(round(amount * STEPS)))
            self.amount.blockSignals(False)
            self.amount_value.setText(f"{amount * 100:.0f}%")
        self.dropouts.setText(f"Audio dropouts this run: {self.engine.underruns}")

    # -- panel -> engine ---------------------------------------------------
    def _on_amount(self, position):
        self.engine.set_lane_rest("reverb", position / STEPS)
        self.amount_value.setText(f"{position / STEPS * 100:.0f}%")

    def _on_slider(self, name, position):
        value = from_slider(name, position)
        self.engine.set_reverb_param(name, value)
        self.values[name].setText(readout(name, self.engine.reverb_params[name]))

    def _on_reset(self):
        self.engine.set_reverb_params(reverb_fx.DEFAULTS)
        self.refresh()

    # -- keys: keep the instrument playable while this window is in front --
    def keyPressEvent(self, ev):
        if ev.key() == QtCore.Qt.Key_Escape or self.key_target is None:
            return super().keyPressEvent(ev)
        self.key_target.keyPressEvent(ev)

    def keyReleaseEvent(self, ev):
        if self.key_target is None:
            return super().keyReleaseEvent(ev)
        self.key_target.keyReleaseEvent(ev)
