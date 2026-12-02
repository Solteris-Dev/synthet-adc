# app.py
"""synthet-adc — a computer-native instrument.

Wires the pieces together:
    PerformanceSurface / ControlBar / EnvelopeEditor   (Qt, surfaces.py)
        -> InputRouter  (the strum/pitch role matrix, input_router.py)
            -> AudioEngine  (synth + FX + recording, audio_engine.py)

The input mode can be flipped from the ControlBar *or* from MIDI (a separate IO
device) — see `_on_midi`.
"""
import json
import os
import sys
import time

from PySide6 import QtCore, QtGui, QtWidgets

from .audio_engine import AudioEngine
from .appearance import INSTRUMENT_STYLE
from .input_router import CLICK_VELOCITY, InputRouter, Mode
from .surfaces import (PerformanceSurface, EnvelopeEditor, ControlBar, FxBar,
                       InstrumentLayout, DEFAULT_SYNTH, is_key_name)
from .settings import SettingsDialog
from .tuning import TuningDialog
from .fx_panel import FxPanel
from .controls import ControlsDialog
from .keymap import KeyMap
from . import branding
from .midi_io import MidiIn
from .midi_notes import MidiNotes
from .firststeps import FirstSteps
from . import demo as demos
from .demo import DemoError, DemoPlayer
from .synth import note_name
from . import storage

N_STRINGS = 6


def recordings_dir():
    """Where Rec takes are written: ``<Music>/synthet-adc``.

    Not the current directory: an installed app is started from a shortcut,
    so its working directory is arbitrary and may not be writable.
    """
    music = QtCore.QStandardPaths.writableLocation(
        QtCore.QStandardPaths.StandardLocation.MusicLocation)
    return os.path.normpath(
        os.path.join(music or os.path.expanduser("~"), "synthet-adc"))


def _new_take_path():
    # The engine creates the folder, and only once there is audio to write.
    return os.path.join(recordings_dir(), time.strftime("take-%Y%m%d-%H%M%S.wav"))


def _claim(path):
    """A file name for a new take that nothing else has. The name is the time
    to the second, so two takes can ask for the same one (stopped within a
    second, or from two open copies of the app): the later one gets "-2",
    "-3"... The file is created empty here, which is what holds the name.

    Returns the name and whether that empty file was made (it is not when
    the place cannot take one; the save then says why)."""
    root, ext = os.path.splitext(path)
    n = 1
    while True:
        candidate = path if n == 1 else f"{root}-{n}{ext}"
        if os.path.isdir(candidate):
            return candidate, False     # not a place for a file
        try:
            os.makedirs(os.path.dirname(candidate) or ".", exist_ok=True)
            os.close(os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return candidate, True
        except FileExistsError:
            n += 1
        except OSError:
            return candidate, False     # cannot create it here


def _drop_if_empty(path):
    """Remove the empty file `_claim` made, after a save to it failed."""
    try:
        if os.path.isfile(path) and os.path.getsize(path) == 0:
            os.remove(path)
    except OSError:
        pass


VOLUME_KEY = "audio/master_percent"

# Whether the app asks for the machine's low-latency sound system (WASAPI on
# Windows; see AudioEngine._open_stream). On Windows the default stream is
# about a fifth of a second behind the hands. Here, and not only in the call
# below, so that the tests can switch it off for the whole app: what a
# machine has would otherwise decide which path they take.
LOW_LATENCY = True
KEYS_KEY = "controls/keys"
MIDI_PLAYS_KEY = "midi/plays"
FIRST_STEPS_KEY = "help/first_steps_done"
# (setting, the panel it belongs to, the panel's attribute)
VIEW_KEYS = (("view/readout", "surface", "show_readout"),
             ("view/hints", "surface", "show_hints"),
             ("view/strong_flicker", "surface", "strong_flicker"),
             ("view/ring", "surface", "ring"),
             ("view/envelope_help", "envelope", "show_help"))


class _Note:
    """As much of a MIDI message as midi_notes.MidiNotes reads."""
    def __init__(self, kind, note, velocity=0):
        self.type, self.note, self.velocity = kind, int(note), int(velocity)


class _DemoStage:
    """What a demo's list is carried out on (see demo.py): this window,
    through the calls its own mouse and keys end in. Nothing here moves the
    real mouse or fakes a real key.

    The player may be playing along, so the stage keeps note of what the
    demo itself has changed (`owns`: the synth, the mode, the chord). When
    the demo ends, each of those is put back to the player's own latest
    choice: the one from before the demo, or one they made while it played
    (see Main._players_choice). The same goes for the strings: `mine` holds
    the strings whose last pluck was the demo's, and those are all that is
    let go when the demo is stopped. A string the player has plucked since
    is theirs, and rings on."""

    def __init__(self, win, notes):
        self.win, self.notes = win, notes
        self.owns = set()
        self.mine = set()                   # strings the demo plucked last
        self.snarling = False               # the demo has the snarl key down

    def _do(self, what, *args):
        return self.win._as_the_demo(what, *args)

    def pluck(self, string, strength):
        # As a sweep of the mouse plucks, with the strength the list gives
        # (a real sweep's comes from its speed and the window's size).
        self._do(self.win.router._fire_strum, int(string), float(strength))

    def click(self, string):
        # As a click on a string plucks (see InputRouter.pointer_pressed),
        # whichever mode the player has the app in by now.
        self._do(self.win.router._fire_strum, int(string), CLICK_VELOCITY, False, "click")

    def key_down(self, control):
        router = self.win.router
        if control not in router.keymap.to_dict():
            return
        if control == "open" or control.startswith(("root_", "quality_")):
            self.owns.add("chord")
        if control == "snarl":
            self.snarling = True
        self._do(router.do, control)

    def key_up(self, control):
        if control == "snarl" and self.snarling:
            self.snarling = False
            self._do(self.win.router.release_held)

    def set_synth(self, name):
        win = self.win
        if name in win.engine.SYNTHS and name != win.engine.synth_name:
            saved = win._demo_saved
            if "synth" not in self.owns:
                # Choosing a synth forgets the envelope edits that could be
                # undone: they were the other synth's. The demo only borrows
                # this one, so the player's are kept for when theirs is back.
                saved["history"] = win.envelope.take_history()
            self.owns.add("synth")
            self._do(win._pick_synth, name)
            if name == saved["synth"]:
                # The list has gone back to the player's own synth by
                # itself: their undo steps are due back now, and the synth
                # is not borrowed any more.
                if saved["history"] is not None:
                    win.envelope.give_history(saved["history"])
                    saved["history"] = None
                self.owns.discard("synth")

    def set_mode(self, name):
        if name in Mode.__members__ and self.win.router.mode is not Mode[name]:
            self.owns.add("mode")
            self._do(self.win.router.set_mode, Mode[name])

    def note_on(self, note, strength, which=None):
        self.notes.down(note, max(1, min(127, round(strength * 127))), which)
        self.mine |= set(self.notes._string_of.values())

    def note_off(self, note, which=None):
        self.notes.up(note, which)

    def heard(self, kind, string=None):
        """Something was played on the app, by the demo or by the player.
        A chord key the player pressed makes the chord theirs; a string
        they plucked is theirs; and a choke of theirs leaves nothing of the
        demo's ringing."""
        ours = self.win._demo_acting
        if kind in ("chord", "open"):
            if not ours:
                self.win._players_choice("chord")
        elif kind == "choke":
            if not ours:
                self.mine.clear()
        elif string is not None:
            if ours:
                self.mine.add(int(string))
            else:
                self.mine.discard(int(string))
                self.notes.taken(int(string))    # a note of the file's on it is over

    def let_go(self, stopped=False):
        """The demo is over: nothing of its own is left held. Stopped, the
        strings it plucked last are let go as well (run out, they ring as
        it left them). The player's strings are not touched either way."""
        held = set(self.notes._string_of.values()) | set(self.notes._pedalled)
        self.notes.release_all()
        if stopped:
            for string in sorted(self.mine - held):
                self.win.engine.release_string(string)
        self.mine.clear()
        if self.snarling:
            self.snarling = False
            self.win.router.release_held()


class Main(QtWidgets.QMainWindow):
    # MIDI arrives on its own thread. Emitting this from there hands the
    # message to the GUI thread, where _on_midi may touch the widgets.
    midiReceived = QtCore.Signal(object)

    def __init__(self, prefs=None):
        """`prefs` is a QSettings to remember per-machine choices in (so far:
        the master volume). Leave it out and nothing is read or saved, which
        is what the tests and the build self-test want."""
        super().__init__()
        self.setWindowTitle("synthet-adc — computer instrument")
        self.prefs = prefs

        self.engine = AudioEngine(n_strings=N_STRINGS, synth=DEFAULT_SYNTH,
                                  low_latency=LOW_LATENCY)
        self.router = InputRouter(self.engine, n_strings=N_STRINGS,
                                  keymap=self._saved_keymap())

        self.surface = PerformanceSurface(self.router, n_strings=N_STRINGS)
        self.envelope = EnvelopeEditor(self.engine)
        self.controls = ControlBar()
        self.fxbar = FxBar()             # sits between the surface and the envelopes

        # Keep the ControlBar's mode combo in sync when the router changes mode
        # from anywhere (UI or MIDI).
        self.router.on_mode_change = self._on_mode_change

        # ControlBar and FxBar -> app.
        self.fxbar.playToggled.connect(self.engine.play)
        self.fxbar.laneChanged.connect(self.envelope.set_active_lane)
        self.fxbar.fxRequested.connect(self._on_fx)
        self._show_synth_options()
        self.controls.recordToggled.connect(self._on_record)
        self.controls.modeChanged.connect(self.router.set_mode)
        self.controls.mode.activated.connect(self._on_mode_picked)
        self.controls.synthChanged.connect(self._on_synth)
        self.controls.warbleToggled.connect(self.engine.set_warble)
        self.controls.muteToggled.connect(self._on_mute)
        # The choke key held down does what Esc does at once.
        self.surface.muteHeld.connect(self.controls.btnMute.toggle)
        # ...and pressed while muted, it lifts the mute.
        self.surface.unmuteAsked.connect(self._unmute)
        self.controls.volumeChanged.connect(self._on_volume)
        self.controls.snapToggled.connect(self.router.set_snap)
        self.controls.ringToggled.connect(self._on_ring)
        self.controls.settingsRequested.connect(self._on_settings)
        self.controls.tuningRequested.connect(self._on_tuning)
        self.fx_panel = None
        # A demo that is playing, if one is (see start_demo), with what it
        # found when it began, to be put back when it ends.
        self._demo = None
        self._demo_saved = None
        self._demo_label = None             # what its last note wrote in the readout
        self._demo_acting = False
        self.controls.saveRequested.connect(self._on_save)
        self.controls.loadRequested.connect(self._on_load)

        # The fixed keys in keymap.py, from anywhere in the window. Esc =
        # panic: toggle the kill switch. Undo and redo are for envelope edits.
        self._fixed_keys = [(QtGui.QKeySequence(keys), action) for keys, action in (
            ("Esc", self.controls.btnMute.toggle),
            ("Ctrl+Z", self._on_undo), ("Ctrl+Shift+Z", self._on_redo),
            ("Ctrl+Y", self._on_redo), ("F1", self._on_controls))]
        for keys, action in self._fixed_keys:
            QtGui.QShortcut(keys, self).activated.connect(action)

        central = QtWidgets.QWidget()
        central.setObjectName("instrument")
        central.setStyleSheet(INSTRUMENT_STYLE)
        lay = InstrumentLayout(central)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)
        lay.addWidget(self.controls)
        lay.addWidget(self.surface, stretch=3)
        lay.addWidget(self.fxbar)
        lay.addWidget(self.envelope, stretch=1)
        self.setCentralWidget(central)
        # The control groups wrap if the opening width is reduced.
        screen = QtGui.QGuiApplication.primaryScreen()
        room = screen.availableGeometry().width() - 80 if screen else 1200
        self.resize(max(self.minimumSizeHint().width(), min(1336, room)), 620)

        # Optional MIDI. Its notes play the strings (see midi_notes), or, as
        # they used to, switch the mode: `midi_plays`, a choice in Settings
        # that is remembered per machine.
        self.midi_plays = self._saved_midi_plays()
        self.midi_notes = MidiNotes(self.engine, N_STRINGS, on_note=self._on_live_note)
        self.midiReceived.connect(self._on_midi)
        self.midi = MidiIn(self.midiReceived.emit)
        opened = self.midi.open()
        ports = MidiIn.available()
        if opened and ports:
            self.controls.status.setText(f"MIDI: {ports[0]}")
        elif self.midi.error:
            self.controls.status.setText(f"MIDI: could not open {self.midi.error}")
        # Keep the audio device visible when a session, MIDI, or transport
        # message takes over the status field.
        device = self.engine.audio_device
        working = self.engine.stream is not None
        output = f"Sound: {device or 'name unavailable'}" if working else "No audio output"
        self.controls.output.setText(output)
        self.controls.level.set_output(device, working=working)
        self._blocks_seen = 0
        self._level_watch = QtCore.QTimer(self)
        self._level_watch.timeout.connect(self._show_level)
        self._level_watch.start(60)

        # The low-latency sound system is there but could not be used: there
        # is sound, on the old stream, and it is late. Say so, with the
        # number, so it is not mistaken for how the instrument is meant to
        # feel. (Nothing is said where there is no such system to use.)
        if self.engine.low_latency_refused and self.engine.stream is not None:
            delay = self.engine.latency
            late = f"by about {delay * 1000:.0f} ms" if delay else "more than it should be"
            self.controls.status.setText(
                f"Sound is delayed {late}: the low-latency output could not be "
                f"used ({self.engine.low_latency_refused})")

        # No audio output: the app is still usable to look around, but there
        # is no sound and nothing drives the playhead, so say so plainly.
        if self.engine.audio_error:
            self.controls.status.setText(
                f"No sound: no audio output ({self.engine.audio_error})")
            # With no stream nothing would carry out queued commands (a synth
            # switch, a loaded session's lanes), so a timer does.
            self._idle_timer = QtCore.QTimer(self)
            self._idle_timer.timeout.connect(self.engine.run_pending)
            self._idle_timer.start(50)
            why = "Needs an audio output device, and none could be opened."
            for button in (self.fxbar.btnPlay, self.controls.btnRec):
                button.setEnabled(False)
                button.setToolTip(why)

        self._load_view()
        self.controls.set_ring_display(self.surface.ring)
        # The first time on this machine: the first steps. (Only where
        # choices are remembered: without that, as in the tests and the
        # build's self-test, the app would walk everyone through them every
        # time.)
        if self.prefs is not None and not self._flag(FIRST_STEPS_KEY, False):
            self.start_first_steps()

        # The audio thread carries on after a block it could not make, so it
        # cannot say anything itself; look once a second and report it.
        self._faults_seen = 0
        self._audio_watch = QtCore.QTimer(self)
        self._audio_watch.timeout.connect(self._check_audio)
        self._audio_watch.start(1000)

        # The engine starts at the low default volume; a level the player
        # chose on an earlier run replaces it.
        if self.prefs is not None:
            try:
                saved = int(self.prefs.value(VOLUME_KEY))
            except (TypeError, ValueError):
                saved = None
            if saved is not None and 0 <= saved <= 100:
                self.engine.set_master(saved)
                self.controls.set_volume_display(saved)

        self.surface.setFocus()

    def _check_audio(self):
        """Report a block the audio thread could not make (the sound card got
        silence for it and the sound goes on; see AudioEngine._stream_callback).
        Said once for each new fault, with the running count."""
        faults = self.engine.faults
        if faults != self._faults_seen:
            self._faults_seen = faults
            self.controls.status.setText(
                f"Audio error ({faults} this run): {self.engine.last_fault}")

    def _show_level(self):
        """Keep the meter beside Vol on what the sound card is being given.
        If no block has been made since the last look, nothing is going out
        (no stream, or one that has stopped asking), and the meter is empty
        whatever the last block held."""
        blocks = self.engine.blocks
        moving = blocks != self._blocks_seen
        self._blocks_seen = blocks
        self.controls.level.set_level(self.engine.level if moving else 0.0)

    def _on_ring(self, on: bool):
        """The strings as the ring of fifths, or straight (ring.py)."""
        self.surface.ring = on
        self._save_view()
        self.surface.setFocus()

    def _on_volume(self, percent: int):
        self.engine.set_master(percent)
        if self.prefs is not None:
            self.prefs.setValue(VOLUME_KEY, int(percent))

    # -- transport --------------------------------------------------------
    def _on_record(self, rec: bool):
        if rec:
            # A take whose save failed earlier is still held. Try once more to
            # save it; a new recording may take its place only if that works
            # or the player says to throw it away.
            if self.engine.has_take() and not self._save_take(_new_take_path()) \
                    and not self._confirm(
                        "Record over the unsaved take?",
                        "The last take has still not been saved.\n\n"
                        "Throw it away and record a new one?"):
                self.controls.set_rec_display(False)
                self.controls.status.setText(
                    "Take not saved. It is still held: press Rec to try saving it again.")
                return
            self.engine.start_record()
        else:
            self.engine.stop_record()
            self._save_take(_new_take_path())

    def _save_take(self, path):
        """Write the take, and do not lose it if that fails: the engine keeps
        the audio until a write succeeds, and the player is asked for another
        place to put it. Returns True once it is saved."""
        if not self.engine.has_take():
            self.controls.status.setText("Nothing recorded")
            return False
        path, made = _claim(path)       # never onto another take's file
        placeholder = path if made else None
        while True:
            try:
                self.engine.render_wav(path)
            except Exception as exc:    # the folder, the disk, libsndfile: anything
                # Tidy away the empty file made to hold the name, and only
                # that one: the next path is the player's own choice, and a
                # file already there is theirs.
                if placeholder is not None:
                    _drop_if_empty(placeholder)
                    placeholder = None
                path = self._ask_take_path(path, exc)
                if not path:
                    self.controls.status.setText(
                        f"Take not saved ({exc}). Press Rec to try saving it again.")
                    return False
                if not os.path.splitext(path)[1]:
                    path += ".wav"
                continue
            self.controls.status.setText(f"Saved {path}")
            return True

    def _ask_take_path(self, failed_path, error):
        """Saving to `failed_path` did not work: ask where to put the take
        instead. Returns "" if the player gives up."""
        desktop = QtCore.QStandardPaths.writableLocation(
            QtCore.QStandardPaths.StandardLocation.DesktopLocation)
        suggestion = os.path.join(desktop or os.path.expanduser("~"),
                                  os.path.basename(failed_path) or "take.wav")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, f"Could not save the take ({error}). Save it somewhere else",
            suggestion, "WAV (*.wav)")
        return path

    # -- mode sync --------------------------------------------------------
    def _on_mode_change(self, mode: Mode):
        if self._demo is not None and not self._demo_acting:
            # The player chose a mode while a demo was on: it is theirs, and
            # is what the app is left in when the demo ends.
            self._players_choice("mode")
        self.controls.set_mode_display(mode)

    def _on_mode_picked(self, _index):
        """The player picked a mode in the list by hand, even the one the
        app is already in (a demo may have put it there): it is theirs."""
        if self._demo is not None and not self._demo_acting:
            self._players_choice("mode")

    def _show_synth_options(self):
        """Show only what the current synth has: its lanes, and Warble."""
        unused = self.engine.idle_lanes()
        self.envelope.set_hidden_lanes(unused)
        self.fxbar.set_idle_lanes(unused)
        self.controls.set_warble_available(self.engine.has_warble())

    def _on_synth(self, name: str):
        by_the_player = self._demo is not None and not self._demo_acting
        if name == self.engine.synth_name:
            if by_the_player:
                self._players_choice("synth")  # the demo's synth, picked: theirs now
            return                             # its button was clicked again: nothing to do
        if self.engine.set_synth(name):
            self._show_synth_options()
            self.envelope.clear_history()      # undo steps belonged to the other synth's lanes
            self.controls.status.setText(self.controls.synths[name].text())
            if by_the_player:
                self._players_choice("synth")  # as for a mode chosen during a demo

    # -- envelope undo ----------------------------------------------------
    def _on_undo(self):
        lane = self.envelope.undo()
        self.controls.status.setText(f"Undo: {lane} envelope" if lane else "Nothing to undo")

    def _on_redo(self):
        lane = self.envelope.redo()
        self.controls.status.setText(f"Redo: {lane} envelope" if lane else "Nothing to redo")

    def _on_settings(self):
        SettingsDialog(self.router, self, on_controls=self._on_controls,
                       surface=self.surface, envelope=self.envelope,
                       on_change=self._save_view, midi=self,
                       on_first_steps=self.start_first_steps,
                       details=self.report_details, on_demo=self.start_demo).exec()

    # -- the first steps, and Help ------------------------------------------
    def _flag(self, key, default):
        """A yes or no remembered on this machine (stored as text on some
        systems); `default` where nothing is remembered."""
        saved = self.prefs.value(key) if self.prefs is not None else None
        if saved is None:
            return default
        return saved if isinstance(saved, bool) else str(saved).lower() == "true"

    def start_first_steps(self):
        """Walk the player through making a sound, on the strings panel (see
        firststeps.py). Done by itself the first time the app runs on a
        machine, and from Settings, Help, whenever it is asked for. A demo
        that is playing is stopped first, and puts back what it borrowed."""
        self.stop_demo()
        self.surface.guide = FirstSteps(N_STRINGS, on_done=self._first_steps_over,
                                        on_seen=self._first_steps_seen,
                                        on_demo=self.start_demo)
        self.surface.setFocus()
        self.surface.update()

    def _first_steps_seen(self):
        """The last task is done, or they were skipped: either way they do
        not come back unasked. (Remembered now, not when the goodbye has
        gone: the app may be closed while it is still up.)"""
        if self.prefs is not None:
            self.prefs.setValue(FIRST_STEPS_KEY, True)

    def _first_steps_over(self, skipped):
        self.surface.guide = None
        self.surface.update()

    # -- demos: the app plays itself ----------------------------------------
    def _as_the_demo(self, do, *args):
        """Do something as the demo, so that it is not taken for the player
        doing it (which would end the demo)."""
        self._demo_acting = True
        try:
            return do(*args)
        finally:
            self._demo_acting = False

    def _pick_synth(self, name):
        self.controls.set_synth_display(name)
        self._on_synth(name)

    def _players_choice(self, what):
        """The player set the mode, the synth or the chord for themselves
        while a demo was playing. It is theirs: what they chose is what is
        put back when the demo ends, even if the demo's list changes the
        same thing again later."""
        saved = self._demo_saved
        if self._demo is None or saved is None:
            return
        self._demo.stage.owns.discard(what)
        if what == "mode":
            saved["mode"] = self.router.mode
        elif what == "synth":
            saved["synth"] = self.engine.synth_name
            saved["history"] = None            # their own switch forgot it, as always
        elif what == "chord":
            # The readout's words for it are whatever fretting it says
            # (None: leave them to that).
            saved.update(root=self.router._chord_root, quality=self.router.quality,
                         chord_quality=self.router.chord_quality,
                         label=None, bend=0.0)

    def start_demo(self, steps=None):
        """Play a demo on the strings panel (see demo.py): the tour the app
        comes with, or `steps`, a demo from a file. True if it started.

        The player can play along: their mouse, keys and choices work as
        ever while it plays, and only its Stop button on the panel ends it.
        When it is over, what the demo itself changed (the mode, the synth,
        the chord) is put back, but not what the player has set for
        themselves meanwhile. Nothing remembered between runs is touched,
        and neither are the envelopes, their undo steps, or Mute: a demo
        started while the app is muted plays unheard, and says so."""
        if not isinstance(steps, dict):         # a button's "checked", or nothing
            steps = demos.tour()
        self.stop_demo()
        notes = MidiNotes(self.engine, N_STRINGS, on_note=self._show_demo_note)
        try:
            player = DemoPlayer(steps, _DemoStage(self, notes), N_STRINGS,
                                on_done=self._demo_over)
        except DemoError as exc:
            self._warn("This demo cannot be played", str(exc))
            return False
        self._demo_saved = {"synth": self.engine.synth_name, "mode": self.router.mode,
                            "root": self.router._chord_root, "quality": self.router.quality,
                            # The chord's own type: a minor strummed on the
                            # Ring with Shift is minor whatever the keys say.
                            "chord_quality": self.router.chord_quality,
                            "label": self.surface._pitch_label,
                            "bend": self.router.current_bend, "history": None}
        self._demo_label = None
        self._demo = player
        self.surface.guide = player
        self.surface.setFocus()
        self.surface.update()
        return True

    def _show_demo_note(self, string, strength, note):
        """A note of the file's was played on `string`. A key of the MIDI
        keyboard that was holding that string holds it no longer (letting
        the key go must not cut the file's note off)."""
        self.midi_notes.taken(string)
        self.router.forget_chord()          # the string has the file's note, not the chord's
        self._show_midi_note(string, strength, note)
        self._demo_label = self.surface._pitch_label

    def _on_live_note(self, string, strength, note):
        """A key of the MIDI keyboard played `string`. If a file is playing
        and had a note on that string, the string is the player's now: the
        file's note ending, or Stop, leaves it alone."""
        self.router.forget_chord()          # the string has the key's note, not the chord's
        if self._demo is not None:
            stage = self._demo.stage
            stage.notes.taken(string)
            stage.mine.discard(string)
        self._show_midi_note(string, strength, note)

    def open_file(self, path):
        """A file chosen with Load…: a MIDI file, or a demo saved as a list
        of steps, is played on the strings; anything else is taken for a
        saved session. True if it was played or loaded."""
        if not path:
            return False
        if demos.is_demo_file(path):
            return self.play_demo_file(path)
        return self._load_session_from(path)

    def play_demo_file(self, path):
        """Play a file as a demo: a MIDI file, or a list of steps saved as
        JSON. True if it started."""
        if not path:
            return False
        try:
            steps = demos.load(path)
        except DemoError as exc:
            self._warn("This file cannot be played", str(exc))
            return False
        if not self.start_demo(steps):
            return False
        self.controls.status.setText(f"Playing {self._demo.name}")
        return True

    def stop_demo(self):
        if self._demo is not None:
            self._demo.skip()

    def _demo_over(self, stopped):
        """The demo has run out, or its Stop button was pressed. Nothing of
        its own is left held; stopped, the strings it plucked last are let
        go as well (run out, its last notes ring as it left them). What the
        player is playing is theirs and is not touched. Then what the demo
        itself changed is put back to the player's latest choice: see
        _DemoStage."""
        player = self._demo
        saved, stage = self._demo_saved, player.stage
        self._demo, self._demo_saved = None, None
        self.surface.guide = None
        if self.controls.status.full_text == f"Playing {player.name}":
            self.controls.status.setText("")
        stage.let_go(stopped)
        self._demo_acting = True
        try:
            if "synth" in stage.owns and saved["synth"] != self.engine.synth_name:
                self._pick_synth(saved["synth"])
            if saved["history"] is not None and saved["synth"] == self.engine.synth_name:
                self.envelope.give_history(saved["history"])
            if "mode" in stage.owns and self.router.mode is not saved["mode"]:
                self.router.set_mode(saved["mode"])
            if "chord" in stage.owns:
                # A chord key takes any bend off, the demo's too. If no bend
                # has been put on since, the one from before comes back with
                # the chord; one the player has put on meanwhile is theirs.
                # (The router's own note of the bend goes with the engine's:
                # it is what the pitch marker shows.)
                bend = self.router.current_bend or saved["bend"]
                self.router.quality = saved["quality"]
                if saved["root"] is None:
                    self.router._chord_root = None
                    self.router.forget_chord()
                    self.engine.open_strings()
                    if saved["label"] is None:      # the player let go of the chord
                        self.surface._on_pitch("open strings")
                else:
                    self.router._fret(saved["root"], saved.get("chord_quality"))
                self.router.current_bend = bend
                self.engine.set_bend(bend)
                if saved["label"] is not None:
                    self.surface._on_pitch(saved["label"])
            elif self._demo_label is not None and self.surface._pitch_label == self._demo_label:
                # The readout still says the demo's last note: back to what it said.
                self.surface._on_pitch(saved["label"])
        finally:
            self._demo_acting = False
        self.surface.update()

    def report_details(self):
        """One line about this copy of the app and where its sound goes, to
        paste into a report of a problem."""
        import platform
        from . import __version__
        engine = self.engine
        if engine.stream is None:
            sound = "no sound device"
        else:
            delay = engine.latency
            sound = ", ".join(part for part in (
                engine.audio_system or "sound", engine.audio_device or "",
                f"{delay * 1000:.0f} ms" if delay else "") if part)
        ports = MidiIn.available()
        midi = (f"could not open {self.midi.error}" if self.midi.error
                else ports[0] if ports and getattr(self.midi, "port", None) is not None else "none")
        return (f"synthet-adc {__version__} · {platform.system()} {platform.release()} · "
                f"Sound: {sound} · MIDI: {midi}")

    def _save_view(self):
        """Remember which on-screen text is switched on."""
        if self.prefs is not None:
            for key, panel, attribute in VIEW_KEYS:
                self.prefs.setValue(key, bool(getattr(getattr(self, panel), attribute)))

    def _load_view(self):
        if self.prefs is None:
            return
        for key, panel, attribute in VIEW_KEYS:
            saved = self.prefs.value(key)
            if saved is not None:           # stored as text on some systems
                on = saved if isinstance(saved, bool) else str(saved).lower() == "true"
                setattr(getattr(self, panel), attribute, on)

    # -- controls ---------------------------------------------------------
    def _saved_keymap(self):
        """The key map, with the player's own keys if any were saved."""
        saved = None
        if self.prefs is not None:
            try:
                saved = json.loads(self.prefs.value(KEYS_KEY) or "null")
            except (TypeError, ValueError):
                saved = None
        # is_key_name: a saved key that Qt does not know by that name is
        # dropped, so its action keeps a key that works.
        return KeyMap(saved if isinstance(saved, dict) else None, is_key=is_key_name)

    def _on_controls(self):
        """Open the list of every control, where the keys can be changed."""
        dialog = ControlsDialog(self.router.keymap, self)
        dialog.changed.connect(self._on_keys_changed)
        dialog.exec()

    def _on_keys_changed(self):
        self.surface.update()               # its hint line names the keys
        if self.prefs is not None:
            self.prefs.setValue(KEYS_KEY, json.dumps(self.router.keymap.to_dict()))

    def _on_tuning(self):
        TuningDialog(self.engine, self).exec()
        self.router.forget_chord()          # "Drop chord → tuning" lets go behind its back

    def fixed_key(self, ev):
        """Carry out a fixed control (Esc, undo, redo, F1) if this key event
        is one; True if it was. For windows of their own, like the FX panel,
        which the shortcuts above do not reach."""
        pressed = QtGui.QKeySequence(ev.keyCombination())
        for keys, action in self._fixed_keys:
            if pressed.matches(keys) == QtGui.QKeySequence.ExactMatch:
                if not ev.isAutoRepeat():
                    action()
                return True
        return False

    def _on_fx(self):
        """Open the FX panel beside the main window. It is not modal, so the
        instrument stays playable while its sliders are moved."""
        if self.fx_panel is None:
            self.fx_panel = FxPanel(self.engine, key_target=self.surface, parent=self,
                                    fixed_keys=self.fixed_key)
        self.fx_panel.refresh()
        self.fx_panel.show()
        self.fx_panel.raise_()

    def _unmute(self):
        self.controls.btnMute.setChecked(False)

    def _on_mute(self, on: bool):
        """Emergency kill switch: silence output and choke every ringing string
        so nothing blares back when unmuted."""
        self.engine.set_mute(on)           # muting kills what is ringing, see there
        self.controls.status.setText("MUTED — press Esc, Space or Mute to resume" if on else "")

    def _saved_midi_plays(self):
        """Whether MIDI notes play the strings (as it comes) or switch the
        mode (as they used to), as last chosen on this machine."""
        return self._flag(MIDI_PLAYS_KEY, True)

    def set_midi_plays(self, on):
        """Choose what MIDI notes do (see _on_midi). Any string a key or the
        pedal is holding is let go first, so no note is left behind with
        nothing to end it."""
        self.midi_notes.release_all()
        self.midi_plays = bool(on)
        if self.prefs is not None:
            self.prefs.setValue(MIDI_PLAYS_KEY, self.midi_plays)

    def _show_midi_note(self, string, strength, note):
        self.surface._on_strum(string, strength)        # the string lights up
        self.surface._on_pitch(note_name(note))

    def _on_midi(self, msg):
        """A MIDI message has come in.

        With `midi_plays`, notes play the strings: each note_on plucks a
        string at that note, note_off lets it go, the sustain pedal holds,
        the pitch wheel bends (see midi_notes.MidiNotes). Without, a note_on
        picks the mode by its note number (mod 3), which is all MIDI did at
        first. Controller 80 steps through the modes either way, so a foot
        switch keeps its job.

        Runs on the GUI thread: the MIDI thread only emits `midiReceived`,
        because changing the mode redraws the mode list and no widget may be
        touched from another thread. The notes take that road too, so that
        everything that plays the engine does it from one thread.
        """
        kind = getattr(msg, "type", None)
        if kind == "control_change" and msg.control == 80:
            if msg.value > 0:
                self.router.cycle_mode()
        elif self.midi_plays:
            self.midi_notes.handle(msg)
        elif kind == "note_on" and msg.velocity > 0:
            modes = list(Mode)
            self.router.set_mode(modes[msg.note % len(modes)])

    # -- session persistence ---------------------------------------------
    def _warn(self, title, text):
        """Tell the player something went wrong (a dialog; tests replace it)."""
        QtWidgets.QMessageBox.warning(self, title, text)

    def _confirm(self, title, text):
        """Ask the player yes or no (a dialog; tests replace it). The safe
        answer, No, is the default."""
        buttons = QtWidgets.QMessageBox.StandardButton
        return QtWidgets.QMessageBox.question(
            self, title, text, buttons.Yes | buttons.No, buttons.No) == buttons.Yes

    def _on_save(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save session", "session.json", "JSON (*.json)")
        if path:
            self._save_session_to(path)

    def _save_session_to(self, path):
        try:
            storage.save_session(path, storage.session_dict(self.router, self.engine))
        except Exception as exc:
            self.controls.status.setText("Session not saved")
            self._warn("Could not save the session",
                       f"{path}\n\n{exc}\n\nNothing was changed on disk.")
            return False
        self.controls.status.setText(f"Saved {os.path.basename(path)}")
        return True

    def _on_load(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load a session, or a MIDI file to play", "",
            "Sessions, MIDI files and demos (*.json *.mid *.midi);;"
            "Sessions and demos (*.json);;MIDI files (*.mid *.midi)")
        if path:
            self.open_file(path)

    def _load_session_from(self, path):
        # A demo that is playing is stopped first: when it ended it would
        # put the chord or the synth it had found back over the session.
        self.stop_demo()
        # apply_session checks the whole file before it changes anything, so
        # a file that is not a session leaves everything as it was, and one
        # with an unusable part loads without that part.
        problem = None
        try:
            storage.apply_session(storage.load_session(path), self.router, self.engine)
        except Exception as exc:
            problem = exc
        # Whatever happened, the controls show what is really selected.
        self.controls.set_synth_display(self.engine.synth_name)
        self.controls.set_warble_display(self.engine.warble_on)
        self.controls.set_snap_display(self.router.snap)
        self._show_synth_options()
        if self.fx_panel is not None:
            self.fx_panel.refresh()
        if problem is not None:
            self.controls.status.setText("Session not loaded")
            self._warn("Could not load the session", f"{path}\n\n{problem}")
            return False
        self.envelope.clear_history()      # those edits were to the old session
        self.controls.status.setText(f"Loaded {os.path.basename(path)}")
        return True

    def closeEvent(self, ev):
        # A recording in progress, or a take still waiting to be saved, is
        # written before the audio is shut down: closing must not lose it.
        if self.engine.recording:
            self.engine.stop_record()
            self.controls.set_rec_display(False)
        # If it cannot be saved and the player gives up choosing a place for
        # it, the window only closes if they say the take may be lost.
        if self.engine.has_take() and not self._save_take(_new_take_path()) \
                and not self._confirm(
                    "Close without saving the take?",
                    "The take could not be saved.\n\nClose synthet-adc and lose it?"):
            ev.ignore()
            return
        # A closed window does nothing more: the FX panel goes with it, and
        # everything that ticks stops (the redraws, the panel's poll, the
        # fault watch). A timer left running would go on calling into a
        # window that is gone.
        if self.fx_panel is not None:
            self.fx_panel.close()
        for timer in self.findChildren(QtCore.QTimer):
            timer.stop()
        self.midi.close()
        self.engine.close()
        return super().closeEvent(ev)


def qt_binding_is_broken():
    """True when this PySide6 mis-counts references on this Python.

    PySide6 6.12.0 on Python 3.10 and 3.11 gives away a reference to None on
    every Qt call that returns nothing. A window repaints with thousands of
    such calls, so the program dies within seconds ("none_dealloc"). This
    measures the fault itself instead of trusting version numbers: a healthy
    binding leaves None's reference count where it was."""
    probe = QtCore.QObject()
    before = sys.getrefcount(None)
    for _ in range(64):
        probe.setObjectName("probe")
    return before - sys.getrefcount(None) >= 32


BROKEN_BINDING_HELP = (
    "This copy of PySide6 ({pyside}) does not work with Python {python}: it "
    "would crash within seconds.\n\n"
    "Install one that does, then start synthet-adc again:\n\n"
    '    pip install "PySide6<6.12"\n\n'
    "(Python 3.12 or later is not affected.)")


def main():
    app = QtWidgets.QApplication(sys.argv)
    if qt_binding_is_broken():
        import PySide6
        text = BROKEN_BINDING_HELP.format(
            pyside=PySide6.__version__, python=".".join(map(str, sys.version_info[:3])))
        print(text, file=sys.stderr)
        QtWidgets.QMessageBox.critical(None, "synthet-adc cannot start", text)
        return 1
    app.setWindowIcon(branding.app_icon())      # every window; empty without a logo
    win = Main(prefs=QtCore.QSettings("synthet-adc", "synthet-adc"))
    win.show()
    if win.engine.audio_error:
        QtWidgets.QMessageBox.warning(
            win, "synthet-adc: no sound",
            "No audio output device could be opened, so synthet-adc will be "
            "silent, and Play and Rec are switched off.\n\n"
            "Connect or enable speakers or headphones in your sound settings, "
            "then start synthet-adc again.\n\n"
            f"Details: {win.engine.audio_error}")
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
