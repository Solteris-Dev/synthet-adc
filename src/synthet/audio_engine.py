# audio_engine.py
"""Real-time audio: synth voices -> FX -> speakers, with recording.

The signal path, in order:

    voice bank (mono) -> bank trim -> FX chain -> gain lane -> soft limiter
        -> [record tap] -> master volume -> sound card

The FX chain is planned as overdrive -> phaser -> reverb -> EQ -> multiband
compressor. Two exist so far: the overdrive (overdrive.py, strings bank
only) and the reverb (reverb.py), which is where the signal becomes stereo.

Improvements over the reference `python-instrument-thingie` engine:
* Output-only `sounddevice` stream (it's a synth — no broken duplex input path).
* The reverb is our own NumPy code, so the instrument needs nothing beyond
  NumPy + sounddevice. `pedalboard` is only used if a plugin is loaded with
  `set_vst3` (nothing in the app calls that yet).
* The playhead-driven `Automation` is sampled inside the callback, so drawn
  envelopes automate gain / brightness / reverb in real time.
* Output safety: a per-bank level trim, a soft limiter and a master volume
  (which starts low) sit between the synth and the sound card.

Control flows in from the GUI thread through a lock-free queue; the audio
callback drains it, so no mutation happens on the audio thread from outside.

Who writes what (each thing has one writer, so nothing needs a lock):

* The voice bank, the FX and `param_targets` (the values the sound is made
  with) belong to the audio thread. The GUI thread asks for changes through
  the queue and only reads them.
* The envelope lanes (`automation`: curves, resting values, loop length)
  belong to the GUI thread, which edits them directly. The audio thread only
  reads them, and a curve swaps its points in whole so a read is never torn.

All of this leans on CPython's global interpreter lock: only one thread runs
Python at a time, so reading or writing one attribute is a single step, and
what one thread wrote in a given order the other sees in that order (the
switch counts in `set_synth` depend on exactly that). It holds on every
Python this app supports. A free-threaded Python, with no such lock, would
need each of these hand-overs looked at again before it could be a target.
"""
import math
import os
import queue
import numpy as np
import soundfile as sf

# sounddevice starts PortAudio when it is imported, and that can fail: on a
# Linux machine with no sound server, say. That must not stop the app (or the
# tests) from loading, so a stand-in takes its place and every attempt to open
# a stream fails in the ordinary way, which the engine already handles.
try:
    import sounddevice as sd
except Exception as _exc:              # pragma: no cover - environment dependent
    class _NoSoundDevice:
        class PortAudioError(Exception):
            pass

        def __init__(self, reason):
            self.reason = reason

        def OutputStream(self, *args, **kwargs):
            raise self.PortAudioError(self.reason)

    sd = _NoSoundDevice(f"audio is unavailable ({type(_exc).__name__}: {_exc})")

from .synth import StringSynth
from .bitstring import BitStringSynth
from .modulokoto import ModuloKotoSynth
from .envelope import Automation, saved_lane
from .levels import DEFAULT_MASTER_PERCENT, bank_trim, master_amp, soft_limit
from . import overdrive as drive_fx
from . import reverb as reverb_fx

# pedalboard is optional — degrade gracefully if it (or a plugin host) is absent.
try:
    from pedalboard import Pedalboard, load_plugin
    _HAVE_PEDALBOARD = True
except Exception:  # pragma: no cover - environment dependent
    Pedalboard = load_plugin = None
    _HAVE_PEDALBOARD = False

# A bank that misbehaves must not be able to load the reverb's feedback loop
# with something that never dies: non-finite samples become silence and the
# rest is held to this range before the FX chain.
FX_INPUT_LIMIT = 4.0


# What is asked of the low-latency sound system, in seconds. It answers with
# a little more: asked for 30 ms, WASAPI reported 35 ms on the machine this
# was measured on, where the least it would give was 22 ms and the stream the
# app used before (Windows' oldest sound system, PortAudio's default there)
# reported about 190 ms: a pluck heard a fifth of a second late. 30 rather
# than the least, for room: with the window redrawing beside it the audio
# thread's slowest block took 12 ms and the sound card's calls came up to
# 19 ms apart. To be tuned by ear, and by whether it crackles.
LOW_LATENCY_SECONDS = 0.03


def _low_latency_output():
    """Where to open a low-latency stream, if this machine has such a thing:
    (device, the sound system's name, extra settings for the stream), or None.

    On Windows that is WASAPI, on its default output device. Shared mode, so
    other programs keep their sound, and with conversion switched on so that
    Windows fits our sample rate and two channels to whatever the device is
    set to. Anywhere else there is no such system to find and the default
    stream is what there is.

    One function, and it never raises: looking must not be what stops the
    app, and tests replace it so that they do not depend on the machine."""
    try:
        for api in sd.query_hostapis():
            if "WASAPI" in api["name"] and api["default_output_device"] >= 0:
                return (api["default_output_device"], api["name"],
                        sd.WasapiSettings(auto_convert=True))
    except Exception:
        pass
    return None


def _default_system_name():
    """The name of the sound system the default stream runs on, or ""."""
    try:
        device = sd.query_devices(kind="output")
        return str(sd.query_hostapis(device["hostapi"])["name"])
    except Exception:
        return ""


def _device_name(device=None):
    """The name of an output device as the system gives it ("Speakers
    (Realtek Audio)"), or "" if it cannot be found out. With no device, the
    one the default stream plays on. Never raises, and tests replace it so
    that they do not depend on the machine."""
    try:
        if device is None:
            return str(sd.query_devices(kind="output")["name"])
        return str(sd.query_devices(device)["name"])
    except Exception:
        return ""


# How fast `AudioEngine.level` falls back after a peak: to this fraction of
# itself with every block (a block is 5 ms, so 20 dB in about a quarter of a
# second). Slow enough for a single pluck to be seen on the meter.
LEVEL_FALL = 0.96


def _finite(value):
    """`value` as a float, or None if it is not a finite number. Everything
    that reaches the audio thread as a number goes through here first: a NaN
    there can make a voice bank raise, and that would end the sound."""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


class AudioEngine:
    # Switchable voice banks sharing one interface (pluck/set_chord/set_bend/render).
    SYNTHS = {"strings": StringSynth, "bitstring": BitStringSynth,
              "modulokoto": ModuloKotoSynth}

    def __init__(self, samplerate=48000, blocksize=256, channels=2, n_strings=6,
                 synth="strings", low_latency=False):
        """`low_latency=True` asks for the stream to be opened on the
        machine's low-latency sound system if it has one (see
        _low_latency_output), with the default stream as the fallback. The
        app asks; left off, the default stream is opened and nothing else is
        looked for."""
        self.sr = samplerate
        self.block = blocksize
        self.ch = channels
        self.n_strings = n_strings

        self.synth_name = synth if synth in self.SYNTHS else "strings"
        self.synth = self.SYNTHS[self.synth_name](samplerate=samplerate, n=n_strings)
        # The persistent open-string tuning (like a guitar's), independent of
        # chord fretting. Chords override the sounding pitches; this survives so
        # every mode can be tuned and restored to it.
        self.tuning = list(self.synth.base)
        # How a chord key meets that tuning: False, it holds the chord's
        # standard-tuning fingering on it; True, each string goes to the
        # nearest note of the named chord (see synth.fret_chord).
        self.fit_chords = False
        self.warble_on = False
        self.automation = Automation(
            seconds=8.0,
            lanes=("gain", "brightness", "reverb", "drive", "bits", "sustain", "snarl"))

        self.q_cmd = queue.Queue()
        self.q_rec = queue.Queue()
        # The take being recorded: its number while Rec is on, None while it
        # is off. One value, so the audio thread reads "recording, and into
        # which take" in a single step. Every recorded block carries the
        # number, see _collect_take.
        self._rec_take = None
        self._take_id = 0
        self.muted = False         # emergency kill switch: silence the output

        # The audio thread's own notes on how the bank is being played, so a
        # new bank can carry on from the old one (see _hand_over).
        self._last_chord = None            # (root, quality) of the last chord fretted
        self._chord_live = False           # ...and whether it is still fretted
        self._fit_live = False             # fit_chords, as the audio thread knows it
        self._warble_live = False
        self._snarl_live = False           # the snarl key, as the audio thread knows it
        self._snarl_hand_live = False      # ...and "only the key snarls"
        self._play_live = False           # Play, as the audio thread has been told
        # Synth switches asked for (counted by the GUI thread) and carried
        # out (by the audio thread). While the two differ, the lanes are
        # already the next synth's but the bank is not, and the audio thread
        # leaves the lanes alone (see set_synth and _follow_play).
        self._switches_asked = 0
        self._switches_done = 0
        self._block_taped = False          # this block has gone into the take

        # Output safety (see the constants at the top of this file).
        self._trim = bank_trim(self.synth_name)
        self._drive_live = self.synth_name in drive_fx.BANKS   # audio thread's copy
        self.master = master_amp(DEFAULT_MASTER_PERCENT)   # target, set by the GUI
        self._master_now = self.master                     # what the last block ended on

        # Live parameter targets (0..1) — the automation and UI write these.
        # Seeded from the active bank's per-synth defaults just below.
        self.param_targets = {"gain": 0.8, "brightness": 0.7, "reverb": 0.15,
                              "drive": 0.0, "bits": 0.85, "sustain": 0.6, "snarl": 0.5}

        # Each synth has its own envelopes: its curves, resting values and
        # loop length. The live ones are in `automation`; what the other
        # synths had when last played is kept here, by synth name, and put
        # back when they are picked again. A synth not played yet starts
        # from its built-in lanes (see factory_lanes).
        self._lane_memory = {}
        lanes = self.factory_lanes(self.synth_name)
        self._apply_lanes(lanes)
        self.param_targets.update(self._rests(lanes))

        # FX. The reverb's wet amount is the `reverb` lane; its other
        # settings live in `reverb_params` (the GUI thread's copy) and reach
        # the audio thread as a ready-made `Tuning` through the queue.
        self.overdrive = drive_fx.Overdrive(samplerate)
        self.drive_params = dict(drive_fx.DEFAULTS)
        self.reverb = reverb_fx.Reverb(samplerate)
        self.reverb_params = dict(reverb_fx.DEFAULTS)
        self.reverb_on = True
        self._reverb_live = True           # the audio thread's copy of reverb_on
        self.board = None                  # a pedalboard plugin chain, see set_vst3

        # Times the sound card ran dry because a block was late (dropouts),
        # and blocks that could not be made at all (see _stream_callback).
        self.underruns = 0
        self.faults = 0
        self.last_fault = ""
        # What is going to the sound card, for the window to show: the peak
        # of what was last handed over (after the master volume and the
        # mute, 0..1, falling back between peaks), and how many blocks have
        # been made. Written by the audio thread only; the window reads.
        self.level = 0.0
        self.blocks = 0
        # The koto's snarl, for the window to show (see _callback). Written
        # by the audio thread only.
        self.snarl_depth = 0.0
        self.ringing = 0

        # Recorded blocks taken off the queue, kept until they are written.
        self._take = []

        # No output device (or one that will not open) must not stop the app
        # from starting: the window still opens, with no sound, and
        # `audio_error` says why.
        self.stream = None
        self.audio_error = ""              # why there is no sound at all
        self.audio_system = ""             # the sound system the stream is on
        self.audio_device = ""             # the output device's name, if known
        self.latency = None               # the output latency it reports, seconds
        self.low_latency_refused = ""      # why the low-latency stream was not used
        self._open_stream(low_latency)

    def _open_stream(self, low_latency):
        """Open and start the output stream: on the low-latency sound system
        if that was asked for and there is one, else (or if that will not
        open, or will not start) the system's default stream, which is what
        the app always used. What was got is written down, so that a
        fallback cannot pass for the real thing: `audio_system`, `latency`,
        and `low_latency_refused` with the reason when the first choice was
        there and could not be used. `audio_error` is only for no sound at
        all."""
        attempts = []
        low = _low_latency_output() if low_latency else None
        if low is not None:
            device, name, extra = low
            attempts.append((name, {"device": device, "latency": LOW_LATENCY_SECONDS,
                                    "extra_settings": extra}))
        attempts.append(("", {}))
        for name, how in attempts:
            stream = None
            try:
                stream = sd.OutputStream(
                    samplerate=self.sr, blocksize=self.block, channels=self.ch,
                    dtype="float32", callback=self._stream_callback, **how)
                stream.start()
            except Exception as exc:
                why = str(exc) or type(exc).__name__
                if stream is not None:     # it opened but would not start:
                    try:                   # close it, nothing else will
                        stream.close()
                    except Exception:
                        pass
                if how:
                    self.low_latency_refused = why
                else:
                    self.audio_error = why
                continue
            self.stream = stream
            self.audio_system = name or _default_system_name()
            self.audio_device = _device_name(how.get("device"))
            self.latency = _finite(getattr(stream, "latency", None))
            return

    # -- command plumbing (called from the GUI thread) --------------------
    def _push(self, kind, payload=None):
        self.q_cmd.put((kind, payload))

    def pluck(self, string, velocity=1.0, burst=True):
        """Pluck a string. `burst=False` marks a pluck that carries no force
        whatever its velocity (a key press): on the Modulo Koto it never
        bursts. The other banks take no notice."""
        if self.muted:
            return                 # the kill switch is down: not played, not kept
        self._push("pluck", (int(string), float(velocity), bool(burst)))

    def play_note(self, string, note, velocity=1.0, burst=False):
        """Pluck a string at a note of its own (a MIDI key): the string
        sounds `note` (a MIDI note number) for this pluck, whatever it is
        tuned or fretted to. Its own note is not changed: plucked again in
        the ordinary way, it is back on it. `burst` as for pluck."""
        if self.muted:
            return                 # the kill switch is down: not played, not kept
        try:
            note = int(note)
        except (TypeError, ValueError, OverflowError):
            return
        if 0 <= note <= 127:
            self._push("note", (int(string), note, float(velocity), bool(burst)))

    def release_string(self, string):
        """Let one string's note go (a MIDI key coming up): it dies away
        quickly, each synth in its own way."""
        self._push("release", int(string))

    def set_chord(self, root_midi, quality="maj", ring_out=False):
        """Fret a chord. With `ring_out`, strings that are ringing keep
        their note and take the new one when they are next plucked;
        without, they bend into it now."""
        self._push("chord", (int(root_midi), str(quality), bool(ring_out)))

    def set_tuning(self, midi_notes):
        """Set the open-string tuning. Records it as the persistent baseline
        (so it survives chord overrides and synth swaps) and applies it now.

        The notes must be MIDI note numbers (0..127); anything else is
        refused and False returned. Fewer notes than strings are continued
        upwards in fourths, as the banks do when they are built."""
        try:
            notes = [int(m) for m in midi_notes]
        except (TypeError, ValueError, OverflowError):
            return False
        if not notes or any(not 0 <= m <= 127 for m in notes):
            return False
        notes = notes[:self.n_strings]
        while len(notes) < self.n_strings:
            notes.append(min(127, notes[-1] + 5))
        self.tuning = notes
        self._push("tuning", list(self.tuning))
        return True

    def set_fit_chords(self, on):
        """Choose how a chord key meets the tuning: the chord's standard
        fingering (off, as it comes) or the named chord fitted to the
        tuning (on). A chord that is held is fretted again the new way:
        ringing strings keep their notes until they are next plucked."""
        self.fit_chords = bool(on)
        self._push("fit", self.fit_chords)

    def restore_tuning(self):
        """Drop any chord override and return the strings to the open tuning."""
        self._push("tuning", list(self.tuning))

    def open_strings(self, ring_out=False):
        """Let go of the chord, as a chord key frets one: with `ring_out`
        the ringing strings keep their notes until they are next plucked."""
        self._push("open", bool(ring_out))

    def set_bend(self, semitones):
        semitones = _finite(semitones)
        if semitones is not None:
            self._push("bend", semitones)

    def set_param(self, name, value):
        value = _finite(value)
        if value is not None:
            self._push("param", (str(name), value))

    def idle_lanes(self):
        """Lanes that do nothing on the current voice bank (the GUI greys
        them): the bank's own `IDLE_LANES`, and `drive` on a bank the
        overdrive does not run on."""
        idle = list(getattr(self.SYNTHS[self.synth_name], "IDLE_LANES", ()))
        if not self.overdrive_available():
            idle.append("drive")
        return tuple(idle)

    def has_warble(self):
        """Whether the current voice bank has the warble effect."""
        return hasattr(self.SYNTHS[self.synth_name], "set_warble")

    # -- each synth's own lanes -------------------------------------------
    def factory_lanes(self, synth):
        """A synth's built-in lanes, as it comes: its DEFAULTS are the
        resting values and its DEFAULT_CURVES (lane -> [(seconds, value),
        ...]) the drawn curves, on a loop of DEFAULT_LOOP seconds."""
        cls = self.SYNTHS[synth]
        rests = getattr(cls, "DEFAULTS", {})
        curves = getattr(cls, "DEFAULT_CURVES", {})
        return {
            "seconds": float(getattr(cls, "DEFAULT_LOOP", 8.0)),
            "lanes": {name: {"points": [tuple(p) for p in curves.get(name, ())],
                             "default": float(rests.get(name, 0.5))}
                      for name in self.automation.lanes},
        }

    def current_lanes(self):
        """The live lanes as plain data, in the same shape as factory_lanes."""
        return {
            "seconds": self.automation.seconds,
            "lanes": {name: {"points": curve.points(), "default": curve.default}
                      for name, curve in self.automation.lanes.items()},
        }

    def _clean_lanes(self, synth, state):
        """`state` (from a session file, so anything may be in it) laid over
        the synth's built-in lanes: what is missing or unusable stays as built in."""
        clean = self.factory_lanes(synth)
        if not isinstance(state, dict):
            return clean
        seconds = state.get("seconds")
        if not isinstance(seconds, bool) and _finite(seconds) is not None:
            clean["seconds"] = _finite(seconds)
        lanes = state.get("lanes")
        for name, lane in (lanes.items() if isinstance(lanes, dict) else ()):
            if name not in clean["lanes"]:
                continue
            usable = saved_lane(lane)
            if usable is None:
                continue                   # not a lane: this one stays as built in
            points, rest = usable
            if rest is None:
                rest = clean["lanes"][name]["default"]
            clean["lanes"][name] = {"points": points, "default": min(1.0, max(0.0, rest))}
        return clean

    def all_lanes(self):
        """Every synth's lanes, for saving: the live ones for the current
        synth, and what the others had when last played. A synth never
        played is left out; it will start from its built-in lanes."""
        lanes = dict(self._lane_memory)
        lanes[self.synth_name] = self.current_lanes()
        return lanes

    def load_all_lanes(self, lanes_by_synth):
        """Replace what each synth remembers (a session was loaded). The
        current synth's lanes change when it is next switched to; the caller
        does that with set_synth(name, keep_current=False)."""
        self._lane_memory = {
            synth: self._clean_lanes(synth, state)
            for synth, state in dict(lanes_by_synth).items() if synth in self.SYNTHS}

    def lane_default(self, name):
        """The current synth's built-in resting value for a lane."""
        return self.factory_lanes(self.synth_name)["lanes"].get(name, {}).get("default", 0.5)

    def lane_default_points(self, name):
        """The current synth's built-in curve for a lane ([] when it is flat)."""
        return list(self.factory_lanes(self.synth_name)["lanes"].get(name, {}).get("points", []))

    def set_lane_rest(self, name, value):
        """Set a lane's resting value: what the parameter is now, and what an
        undrawn lane holds while Play is on. A drawn lane still overrides it."""
        value = _finite(value)
        if value is None:
            return
        value = min(1.0, max(0.0, value))
        lane = self.automation.lanes.get(name)
        if lane is not None:
            lane.default = value           # the lane itself: the GUI thread's
        # The value the sound is made with is the audio thread's. Through the
        # queue it lands after a synth switch still waiting there, which sets
        # every value to the new synth's resting ones.
        self._push("rest", (str(name), value))

    def set_synth(self, name, keep_current=True):
        """Swap the voice bank. The instance is built here, on the GUI
        thread, and handed to the audio thread through the queue. The audio
        thread puts it in place and gives it the notes, bend and warble the
        old bank was playing (see _hand_over), so changes still waiting in
        the queue ahead of the switch are not lost.

        The envelopes change with it, and at once, since they are the GUI
        thread's: the synth being left keeps its lanes as they are now, and
        the one being picked gets back the lanes it had (or its built-in
        ones, the first time). An edit made straight after this call is
        therefore an edit to the synth just picked. `keep_current=False`
        skips the keeping, for a session load that has just replaced them."""
        if name not in self.SYNTHS:
            return False
        inst = self.SYNTHS[name](samplerate=self.sr, n=self.n_strings)
        if keep_current:
            self._lane_memory[self.synth_name] = self.current_lanes()
        lanes = self._lane_memory.pop(name, None) or self.factory_lanes(name)
        # From here until the audio thread has carried the switch out, the
        # lanes are the next synth's while the bank is still this one. The
        # count tells the audio thread to leave the lanes alone for that
        # long (see _follow_play). Without it, with Play on, the old bank
        # would play a block or two with the next synth's envelope values.
        self._switches_asked += 1
        self._apply_lanes(lanes)
        self.synth_name = name
        # The trim, the overdrive gate and the resting values travel with
        # the bank, so the audio thread changes all of them in one block.
        self._push("synth", (inst, bank_trim(name), name in drive_fx.BANKS,
                             self._rests(lanes), self._switches_asked))
        return True

    def set_warble(self, on: bool):
        self.warble_on = bool(on)
        self._push("warble", self.warble_on)

    def damp_all(self):
        """Choke every ringing string (the banks decide what dying means:
        instant for strings/bitstring, quantum evaporation for the koto)."""
        self._push("damp", None)

    def snarl(self, on: bool):
        """The snarl key went down (True) or came up. On the Modulo Koto the
        strings snarl for as long as it is held (see hold_snarl there); the
        other banks have no snarl and take no notice."""
        self._push("snarl", bool(on))

    def snarl_by_hand(self, on: bool):
        """Leave the koto's snarl to the snarl key alone (True: no pluck
        starts one, however hard), or let a pluck's force start it again."""
        self._push("snarl_hand", bool(on))

    # -- transport --------------------------------------------------------
    def play(self, on: bool):
        """Start or stop the playhead. The flag on `automation` is there for
        the GUI to read at once. The audio thread is told through the queue,
        so that a stop and a pluck made one after the other are carried out
        in that order, whenever in a block they arrive.

        A stop takes the resting values with it, as they are at this moment:
        they are what every parameter goes back to. (Left for the audio
        thread to look up when it gets to the stop, a resting value changed
        after a later pluck would reach back to an earlier one.)"""
        on = bool(on)
        self.automation.playing = on
        rests = None if on else {name: lane.default
                                 for name, lane in self.automation.lanes.items()}
        self._push("play", (on, rests))

    @property
    def recording(self):
        return self._rec_take is not None

    def start_record(self):
        """Begin a new take. Anything recorded before and never saved is
        dropped, so it cannot end up at the front of this one. The take gets
        a new number: a block the audio thread was still writing when the
        last take was stopped carries the old number and is thrown away
        when it arrives."""
        self._collect_take()
        self._take = []
        self._take_id += 1              # always: also when a recording was running
        self._rec_take = self._take_id

    def stop_record(self):
        """End the take. A block the audio thread is writing at this very
        moment (5 ms at the default settings) may arrive too late to be part
        of it."""
        self._rec_take = None

    def set_mute(self, on: bool):
        """Emergency kill switch. Read live in the callback (an atomic bool),
        so it silences the output on the very next block.

        Muting kills the sound outright instead of leaving it to die away
        unheard: the voice bank is replaced by a silent copy of itself and
        the FX are emptied, so nothing that was ringing (a koto drone, a
        reverb tail) can come back when the mute is lifted, however short the
        mute was. Plucks made while muted are ignored. The bank and FX keep
        running, and a recording keeps its length, with silence for the
        muted stretch."""
        on = bool(on)
        if on and not self.muted:
            self.muted = True
            self._push("kill", self.SYNTHS[self.synth_name](
                samplerate=self.sr, n=self.n_strings))
        self.muted = on

    def set_master(self, percent):
        """Master volume from the 0-100 slider. Read live in the callback (an
        atomic float), which ramps to it over one block so moving the slider
        does not click."""
        self.master = master_amp(percent)

    # -- overdrive --------------------------------------------------------
    def overdrive_available(self):
        """Whether the current voice bank runs the overdrive at all."""
        return self.synth_name in drive_fx.BANKS

    def set_drive_param(self, name, value):
        """Change one overdrive setting (see overdrive.PARAMS). How hard it is
        driven is the `drive` lane, not a setting here."""
        if name not in drive_fx.PARAMS:
            return False
        self.drive_params[name] = drive_fx.clamp_param(name, value)
        self._push("drive", drive_fx.derive(self.sr, self.drive_params))
        return True

    def set_drive_params(self, params):
        for name, value in dict(params).items():
            if name in drive_fx.PARAMS:
                self.drive_params[name] = drive_fx.clamp_param(name, value)
        self._push("drive", drive_fx.derive(self.sr, self.drive_params))

    # -- reverb -----------------------------------------------------------
    def set_reverb_param(self, name, value):
        """Change one reverb setting (see reverb.PARAMS). The new delays and
        filters are worked out here, on the caller's thread, and swapped in
        whole by the audio thread."""
        if name not in reverb_fx.PARAMS:
            return False
        self.reverb_params[name] = reverb_fx.clamp_param(name, value)
        self._push("reverb", reverb_fx.derive(self.sr, self.reverb_params))
        return True

    def set_reverb_params(self, params):
        """Replace several reverb settings at once (session load, reset)."""
        for name, value in dict(params).items():
            if name in reverb_fx.PARAMS:
                self.reverb_params[name] = reverb_fx.clamp_param(name, value)
        self._push("reverb", reverb_fx.derive(self.sr, self.reverb_params))

    def set_reverb_enabled(self, on: bool):
        self.reverb_on = bool(on)
        self._push("reverb_on", self.reverb_on)

    def _apply_lanes(self, state):
        """GUI thread: make `state` (see factory_lanes) the live lanes: every
        curve, each lane's resting value and the loop length. The values the
        sound is made with are not touched here; they follow on the audio
        thread (see the "synth" command)."""
        self.automation.set_seconds(state["seconds"])
        for name, lane in self.automation.lanes.items():
            saved = state["lanes"].get(name)
            if saved is None:
                continue
            lane.set_points(saved["points"])       # swapped in whole, see Curve
            lane.default = float(saved["default"])

    @staticmethod
    def _rests(state):
        """Each lane's resting value, from lanes in the factory_lanes shape."""
        return {name: float(lane["default"]) for name, lane in state["lanes"].items()}

    # -- FX ---------------------------------------------------------------
    def set_vst3(self, path):
        """Insert a VST3/AU plugin ahead of the built-in FX (no-op without
        pedalboard, which is GPLv3 and never part of the Windows download)."""
        if not _HAVE_PEDALBOARD:
            return False
        plugin = load_plugin(path)
        chain = list(self.board) if self.board else []
        chain.insert(0, plugin)
        self.board = Pedalboard(chain)
        return True

    # -- the audio callback ----------------------------------------------
    def _hand_over(self, bank):
        """Audio thread: put `bank` in the sounding bank's place, playing
        what that one was playing: the same notes, the same bend, warble on
        or off, and the chord the warble follows. Both a synth switch and the
        mute (which swaps in a silent copy) come through here, so neither can
        forget one of these.

        It happens here, not where the bank is built, because the queue may
        still hold a tuning or a chord from before the switch was asked for;
        by now those have been carried out on the old bank."""
        old = self.synth
        # In place first: whatever goes wrong in what follows, the new bank
        # is the one that plays. (No block is made between here and the end
        # of this command, so it is never heard half set up.)
        self.synth = bank
        # The open tuning first; then the chord, fretted on it as the old
        # bank had it. A chord that has been let go of is still fretted for
        # a moment, only so the bank knows major from minor (its warble
        # plays the chord's arpeggio), and then let go of again.
        bank.set_tuning(list(old.open), glide=0.0)
        if self._last_chord is not None:
            bank.set_chord(*self._last_chord, glide=0.0, fit=self._fit_live)
            if not self._chord_live:
                bank.open_strings(glide=0.0)
        bank.set_bend(old.bend, glide=0.0)
        if hasattr(bank, "set_warble"):
            bank.set_warble(self._warble_live)
        if hasattr(bank, "hold_snarl"):
            bank.hold_snarl(self._snarl_live)      # the key may still be down
        if hasattr(bank, "snarl_by_hand"):
            bank.snarl_by_hand(self._snarl_hand_live)

    def _lanes_are_this_banks(self):
        """Audio thread: whether the lanes belong to the bank that is
        sounding. They do not while a synth switch is on its way: the GUI
        thread counts a switch before it touches a lane, and the two counts
        differ until the bank has been handed over.

        Always read the lanes first and ask this afterwards. If the answer is
        still yes then, no switch had begun while they were being read, so
        what was read is this bank's. Asked first, a switch could slip in
        between the question and the reading."""
        return self._switches_done == self._switches_asked

    def _tell_bank(self):
        """Audio thread: give the bank the values it plays with all the time
        (the Bitstring's and the koto's lattice depth, tone and sustain are
        live, not fixed at the pluck; the koto's snarl takes its length from
        the snarl lane when a pluck starts it). Done every block, and before
        each pluck, so a note is always struck with the values of that
        moment."""
        pt = self.param_targets
        if hasattr(self.synth, "set_params"):
            self.synth.set_params(brightness=pt["brightness"], bits=pt["bits"],
                                  sustain=pt["sustain"], snarl=pt["snarl"])

    def _follow_play(self, frames):
        """Audio thread: while Play is on, move the playhead on and let the
        drawn envelopes drive the parameters. A lane overrides its resting
        value while Play is on, and only then (the "play" command puts
        everything back to rest when it goes off).

        While a synth switch is on its way the lanes are not used: they are
        already the next synth's, and this bank goes on playing with the
        values it has."""
        if not self._play_live:
            return
        # Worked out to one side first, and only kept if the lanes were this
        # bank's all along (asked after reading: see there). The playhead is
        # held too: moved on while a switch is on its way, it would wrap in
        # the next synth's loop, which may never come to play.
        auto = self.automation
        head = auto.playhead + frames / self.sr
        seconds = auto.seconds
        if head >= seconds:
            head %= seconds        # modulo: the loop may just have been shortened
        values = {name: curve.sample(head) for name, curve in auto.lanes.items()}
        if not self._lanes_are_this_banks():
            return
        auto.playhead = head
        for name, val in values.items():
            if name in self.param_targets:
                self.param_targets[name] = val

    def _apply_commands(self, muted=False):
        try:
            while True:
                kind, payload = self.q_cmd.get_nowait()
                if kind == "pluck":
                    if muted:
                        continue           # the kill switch is down: not played
                    i, vel, burst = payload
                    self._tell_bank()      # struck with the values of this moment
                    self.synth.pluck(i, vel, brightness=self.param_targets["brightness"],
                                     burst=burst)
                elif kind == "note":
                    if muted:
                        continue
                    i, note, vel, burst = payload
                    self._tell_bank()
                    self.synth.pluck(i, vel, brightness=self.param_targets["brightness"],
                                     burst=burst, note=note)
                elif kind == "release":
                    if hasattr(self.synth, "release"):
                        self.synth.release(payload)
                elif kind == "play":
                    on, rests = payload
                    if self._play_live and not on:
                        # The lanes stop driving the sound: back to the
                        # resting values, as they were when the stop was made.
                        for name, value in rests.items():
                            if name in self.param_targets:
                                self.param_targets[name] = value
                    self._play_live = on
                elif kind == "kill":
                    # A silent bank of the same kind takes over.
                    same = type(payload) is type(self.synth)
                    try:
                        if same:
                            self._hand_over(payload)
                        elif hasattr(self.synth, "damp_all"):   # the bank changed meanwhile
                            self.synth.damp_all()
                    finally:
                        # Whatever went wrong above, what was ringing is gone:
                        # it must not be there when the mute is lifted.
                        if same:
                            self.synth = payload
                        self.overdrive.reset()
                        self.reverb.reset()
                elif kind == "chord":
                    root, quality, ring_out = payload
                    self.synth.set_chord(root, quality, ring_out=ring_out,
                                         fit=self._fit_live)
                    self._last_chord = (root, quality)
                    self._chord_live = True
                elif kind == "fit":
                    self._fit_live = payload
                    if self._chord_live and self._last_chord is not None:
                        self.synth.set_chord(*self._last_chord, ring_out=True, fit=payload)
                elif kind == "tuning":
                    self.synth.set_tuning(payload)
                    self._chord_live = False
                elif kind == "open":
                    self.synth.open_strings(ring_out=payload)
                    self._chord_live = False
                elif kind == "bend":
                    self.synth.set_bend(payload)
                elif kind == "param":
                    name, value = payload
                    self.param_targets[name] = float(np.clip(value, 0.0, 1.0))
                elif kind == "synth":
                    bank, trim, drive_live, rests, number = payload
                    try:
                        self._hand_over(bank)
                    finally:
                        # The switch is made whole, whatever went wrong in
                        # carrying over how the old bank was being played:
                        # the bank, its level, its resting values and the
                        # count move together. Any one of them left behind
                        # would have one synth playing with another's
                        # settings, or the envelopes frozen for good.
                        self.synth = bank
                        self._trim, self._drive_live = trim, drive_live
                        self.overdrive.reset()
                        # This synth's own resting values. A playing envelope
                        # writes over them later in this same block, as usual.
                        for name, value in rests.items():
                            if name in self.param_targets:
                                self.param_targets[name] = value
                        self._switches_done = number
                elif kind == "rest":
                    name, value = payload
                    if name in self.param_targets:
                        self.param_targets[name] = value
                elif kind == "drive":
                    self.overdrive.tuning = payload
                elif kind == "warble":
                    self._warble_live = bool(payload)
                    if hasattr(self.synth, "set_warble"):
                        self.synth.set_warble(payload)
                elif kind == "reverb":
                    self.reverb.tuning = payload
                elif kind == "reverb_on":
                    if payload and not self._reverb_live:
                        self.reverb.reset()        # no stale tail from before
                    self._reverb_live = payload
                elif kind == "damp":
                    if hasattr(self.synth, "damp_all"):
                        self.synth.damp_all()
                elif kind == "snarl":
                    self._snarl_live = bool(payload)
                    if hasattr(self.synth, "hold_snarl"):
                        self.synth.hold_snarl(payload)
                elif kind == "snarl_hand":
                    self._snarl_hand_live = bool(payload)
                    if hasattr(self.synth, "snarl_by_hand"):
                        self.synth.snarl_by_hand(payload)
        except queue.Empty:
            pass

    def run_pending(self):
        """Carry out queued commands when there is no audio stream to do it
        (no output device). Synth switches, lanes and settings then still
        take effect, so the silent app shows what it would play."""
        if self.stream is None:
            self._apply_commands(self.muted)
            self._follow_play(0)           # nothing moves the playhead: no sound

    def _stream_callback(self, outdata, frames, time, status):
        """What the sound card calls for each block. If making a block fails,
        the card is given silence for it and asks again for the next one: an
        error then costs one block (5 ms), not the sound for the rest of the
        run, which is what letting the error out of here would cost. It is
        counted, and the FX panel shows the count."""
        self._block_taped = False
        try:
            self._callback(outdata, frames, time, status)
        except Exception as exc:
            outdata.fill(0)
            self.level = 0.0               # silence is what the card got
            # A take is as long as the time it covers: the silence that was
            # heard goes into it, or everything after would move up.
            take = self._rec_take
            if take is not None and not self._block_taped:
                try:
                    self.q_rec.put_nowait(
                        (take, np.zeros((frames, self.ch), dtype=np.float32)))
                except queue.Full:
                    pass
            self.faults += 1
            self.last_fault = f"{type(exc).__name__}: {exc}"

    def _callback(self, outdata, frames, time, status):
        if status is not None and getattr(status, "output_underflow", False):
            self.underruns += 1
        muted = self.muted                 # one read, the same for the whole block
        self._apply_commands(muted)

        self._follow_play(frames)

        # Continuous timbre params flow to the voice bank every block (the
        # Bitstring's lattice depth / tone / sustain are live, not pluck-time).
        pt = self.param_targets
        self._tell_bank()

        mono = self.synth.render(frames)
        # For the window to show a snarl: how deep it is and which strings
        # are ringing, as the bank reports them (a bank with no snarl
        # reports nothing). Nothing shows while muted: nothing is heard.
        self.snarl_depth = 0.0 if muted else float(getattr(self.synth, "snarl_depth", 0.0))
        self.ringing = int(getattr(self.synth, "ringing", 0))

        if self.board is not None:
            mono = self.board(mono.reshape(-1, 1), self.sr, reset=False).reshape(-1)

        # The bank trim goes ahead of the FX chain so every bank reaches it
        # at a comparable level.
        mono = np.nan_to_num(np.asarray(mono, dtype=np.float64),
                             nan=0.0, posinf=0.0, neginf=0.0) * self._trim
        np.clip(mono, -FX_INPUT_LIMIT, FX_INPUT_LIMIT, out=mono)
        if self._drive_live:
            # Also at zero: that is when the overdrive lets go of what it
            # was holding, so that it cannot ring when it is turned up again.
            mono = self.overdrive.process(mono, pt["drive"])
        if self._reverb_live:
            wide = self.reverb.process(mono, pt["reverb"])        # (frames, 2)
        else:
            wide = np.repeat(mono.reshape(-1, 1), 2, axis=1)

        # Output safety: the gain lane, then the limiter, then the master
        # volume last so it caps everything before it.
        wide = soft_limit(wide * float(pt["gain"]))
        if self.ch == 2:
            stereo = wide.astype(np.float32)
        else:                                   # mono device, or more than two outputs
            stereo = np.zeros((frames, self.ch), dtype=np.float32)
            if self.ch == 1:
                stereo[:, 0] = wide.mean(axis=1)
            else:
                stereo[:, :2] = wide
        np.nan_to_num(stereo, copy=False)      # never hand NaN to the sound card
        # Emergency kill switch. Everything above still ran, so the bank and
        # the FX move on in time while muted, but nothing is let through:
        # the output, and a take being recorded, get silence.
        if muted:
            stereo.fill(0.0)

        # A take is what was played, not how loud it was monitored: record
        # before the master volume.
        take = self._rec_take               # one read: recording, and into which take
        if take is not None:
            try:
                self.q_rec.put_nowait((take, stereo.copy()))
                self._block_taped = True
            except queue.Full:
                pass

        target = self.master
        if target == self._master_now:
            stereo *= np.float32(target)
        else:
            ramp = np.linspace(self._master_now, target, frames, dtype=np.float32)
            stereo *= ramp.reshape(-1, 1)
            self._master_now = target
        # Nothing above can exceed the limiter's ceiling, so this never
        # triggers today. It is the last line of defence if a later change
        # puts something after the limiter.
        np.clip(stereo, -1.0, 1.0, out=stereo)
        outdata[:] = stereo
        # For the window's meter: what the card was just given.
        peak = float(np.max(np.abs(stereo))) if frames else 0.0
        self.level = max(peak, self.level * LEVEL_FALL)
        self.blocks += 1

    # -- rendering out ----------------------------------------------------
    def _collect_take(self):
        """Move recorded blocks from the queue into the take. A block from
        an earlier take (the audio thread was still writing it when that take
        was stopped) is dropped: it belongs to nothing any more."""
        try:
            while True:
                take, block = self.q_rec.get_nowait()
                if take == self._take_id:
                    self._take.append(block)
        except queue.Empty:
            pass

    def has_take(self):
        """Whether there is recorded audio that has not been written yet."""
        self._collect_take()
        return bool(self._take)

    def discard_take(self):
        self._collect_take()
        self._retire_take()

    def _retire_take(self):
        """The take is finished with (written, or thrown away): empty it.
        If the recording has stopped, move on to a new number as well, so a
        block of it that is still on its way from the audio thread is dropped
        instead of starting a take of its own. A recording still running
        keeps its number: the blocks made since are the start of what it
        records next, and none of them is lost."""
        self._take = []
        if self._rec_take is None:
            self._take_id += 1

    def render_wav(self, path):
        """Write the take to `path`. Returns False when nothing was recorded.

        The audio is only let go once the file has been written. If writing
        fails, for whatever reason (the folder, the disk, a name libsndfile
        will not take), the error is raised and the take is still here, so
        the caller can try another path."""
        self._collect_take()
        if not self._take:
            return False
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        sf.write(path, np.concatenate(self._take, axis=0), self.sr)
        self._retire_take()
        return True

    def close(self):
        if self.stream is None:
            return
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass
