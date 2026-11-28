# midi_io.py
"""MIDI input — the optional "separate IO device" that can drive the mode switch.

Threaded reader (from the reference project), degrading gracefully if `mido`
or a backend isn't available so the app still runs MIDI-less. A port that is
listed but will not open (unplugged a moment ago, busy) is treated the same
way: MIDI is optional, so it must never stop the app from starting.
"""
import threading
import time

try:
    import mido
    _HAVE_MIDI = True
except Exception:  # pragma: no cover - environment dependent
    mido = None
    _HAVE_MIDI = False

# How long the reader waits before looking again when nothing has arrived.
# Looking without a pause would keep a CPU core busy for as long as a port is
# open; 2 ms is far below what a foot switch or pad needs.
POLL_SECONDS = 0.002


class MidiIn:
    def __init__(self, on_message):
        self.on_message = on_message
        self._stop = False
        self.port = None
        self.thread = None
        self.error = ""            # why the port could not be opened, if it could not

    @staticmethod
    def available():
        if not _HAVE_MIDI:
            return []
        try:
            return mido.get_input_names()
        except Exception:
            return []

    def open(self, name=None):
        if not _HAVE_MIDI:
            return False
        names = self.available()
        port_name = name or (names[0] if names else None)
        if not port_name:
            return False
        try:
            self.port = mido.open_input(port_name)
        except Exception as exc:
            self.port = None
            self.error = f"{port_name}: {exc}"
            return False
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return True

    def _loop(self):
        while not self._stop:
            try:
                pending = list(self.port.iter_pending())
            except Exception:
                return                 # the port went away: stop reading
            for msg in pending:
                try:
                    self.on_message(msg)
                except Exception:
                    pass
            if not pending:
                time.sleep(POLL_SECONDS)

    def close(self):
        self._stop = True
        if self.port:
            try:
                self.port.close()
            except Exception:
                pass
