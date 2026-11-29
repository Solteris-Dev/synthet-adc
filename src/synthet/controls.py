# controls.py
"""The Controls window: every control in one list, and the place where the
keyboard ones are changed.

It is drawn from the same table the instrument plays from (keymap.py). The
keyboard rows have a button showing the key: click it, press the new key.
If that key was already used in the same mode, the two swap, so nothing is
left without a key. Pointer gestures and the fixed shortcuts are listed too,
without buttons, so the window shows the whole instrument.
"""
from PySide6 import QtCore, QtWidgets

from . import keymap as km
from .appearance import INSTRUMENT_STYLE, SECONDARY
from .input_router import MODE_LABELS, Mode
from .surfaces import key_name

_WAITING = "press a key…"


class ControlsDialog(QtWidgets.QDialog):
    changed = QtCore.Signal()               # a binding changed

    def __init__(self, keymap, parent=None):
        super().__init__(parent)
        self.keymap = keymap
        self.setWindowTitle("synthet-adc · Controls")
        self.setMinimumSize(520, 420)
        self.setStyleSheet(INSTRUMENT_STYLE)
        self._listening = None              # the action waiting for a key, if any
        outer = QtWidgets.QVBoxLayout(self)

        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        outer.addWidget(self.note)

        inner = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(inner)
        grid.setColumnStretch(0, 1)
        grid.setVerticalSpacing(4)
        self._grid, self._row = grid, 0
        self.buttons = {}                   # action -> the button showing its key

        for context, (mode, summary) in km.CONTEXTS.items():
            title = MODE_LABELS[Mode[mode]] if mode in Mode.__members__ else "Every mode"
            self._heading(title, summary)
            for gesture, what in km.POINTER[context]:
                self._fixed(what, gesture)
            for action, label, ctx, _key in km.ACTIONS:
                if ctx == context:
                    self._bindable(action, label)

        self._heading("Envelope editor", "On the lane picked in the strip above it")
        for gesture, what in km.ENVELOPE_POINTER:
            self._fixed(what, gesture)

        self._heading("Always", "These cannot be changed")
        for key, what in km.FIXED_KEYS:
            self._fixed(what, key)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        scroll.setFocusPolicy(QtCore.Qt.NoFocus)
        outer.addWidget(scroll, stretch=1)

        box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        self.btnDefaults = box.addButton("Default keys", QtWidgets.QDialogButtonBox.ResetRole)
        self.btnDefaults.setToolTip("Put every key back to how it came")
        self.btnDefaults.clicked.connect(self._on_defaults)
        box.rejected.connect(self.accept)
        box.accepted.connect(self.accept)
        for b in box.buttons():             # so Space and Enter stay free to be bound
            b.setFocusPolicy(QtCore.Qt.NoFocus)
        outer.addWidget(box)
        self._refresh()

    # -- building the list --------------------------------------------------
    def _heading(self, title, summary):
        label = QtWidgets.QLabel(
            f"<b>{title}</b> &nbsp; <span style='color:{SECONDARY}'>{summary}</span>")
        if self._row:
            self._grid.setRowMinimumHeight(self._row, 10)
            self._row += 1
        self._grid.addWidget(label, self._row, 0, 1, 2)
        self._row += 1

    def _fixed(self, what, how):
        self._grid.addWidget(QtWidgets.QLabel(what), self._row, 0)
        shown = QtWidgets.QLabel(how)
        shown.setProperty("quiet", True)
        shown.setWordWrap(True)
        self._grid.addWidget(shown, self._row, 1)
        self._row += 1

    def _bindable(self, action, label):
        self._grid.addWidget(QtWidgets.QLabel(label), self._row, 0)
        button = QtWidgets.QPushButton()
        button.setFocusPolicy(QtCore.Qt.NoFocus)
        button.setMinimumWidth(110)
        button.setToolTip("Click, then press the key to use")
        button.clicked.connect(lambda _checked=False, a=action: self.listen_for(a))
        self._grid.addWidget(button, self._row, 1)
        self.buttons[action] = button
        self._row += 1

    def _refresh(self, message=""):
        for action, button in self.buttons.items():
            waiting = action == self._listening
            button.setText(_WAITING if waiting else (self.keymap.key(action) or "(none)"))
            button.setStyleSheet("font-weight:bold;" if waiting else "")
        self.note.setText(message or (
            "Click a key to change it, then press the new one. Esc cancels. "
            "The same key can be used in different modes."))

    # -- changing a key -----------------------------------------------------
    def listen_for(self, action):
        """Wait for the next key press and give that key to `action`."""
        self._listening = action
        self.grabKeyboard()                 # every key comes here, Space and Enter too
        self._refresh(f"Press the key for: {km.LABEL_OF[action]}. Esc cancels.")

    def _stop_listening(self, message=""):
        self._listening = None
        self.releaseKeyboard()
        self._refresh(message)

    def keyPressEvent(self, ev):
        if self._listening is None:
            return super().keyPressEvent(ev)
        if ev.key() == QtCore.Qt.Key_Escape:
            return self._stop_listening()
        name = key_name(ev)
        if not name:
            return                          # a bare Shift or Ctrl: keep waiting
        action = self._listening
        if not km.can_bind(name):
            return self._refresh(f"{name} is kept for the app itself. Press another key "
                                 f"for: {km.LABEL_OF[action]}. Esc cancels.")
        try:
            other = self.keymap.bind(action, name)
        except ValueError as exc:           # the swap is not possible: says why
            return self._refresh(f"{exc} Or press another key for: "
                                 f"{km.LABEL_OF[action]}. Esc cancels.")
        message = f"{km.LABEL_OF[action]}: {name}."
        if other is not None:
            message += (f" {km.LABEL_OF[other]} had that key and now has "
                        f"{self.keymap.key(other)}.")
        self._stop_listening(message)
        self.changed.emit()

    def _on_defaults(self):
        if self._listening is not None:
            self._stop_listening()
        self.keymap.reset()
        self._refresh("Every key is back to how it came.")
        self.changed.emit()

    def closeEvent(self, ev):
        if self._listening is not None:
            self._stop_listening()
        super().closeEvent(ev)

    def done(self, result):                 # Close button and Esc both end here
        if self._listening is not None:
            self._stop_listening()
        super().done(result)
