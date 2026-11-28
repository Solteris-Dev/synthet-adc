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
"""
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
from .envelope import Automation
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


class AudioEngine:
    # Switchable voice banks sharing one interface (pluck/set_chord/set_bend/render).
    SYNTHS = {"strings": StringSynth, "bitstring": BitStringSynth,
              "modulokoto": ModuloKotoSynth}

    def __init__(self, samplerate=48000, blocksize=256, channels=2, n_strings=6,
                 synth="strings"):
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
        self.warble_on = False
        self.automation = Automation(
            seconds=8.0,
            lanes=("gain", "brightness", "reverb", "drive", "bits", "sustain"))

        self.q_cmd = queue.Queue()
        self.q_rec = queue.Queue()
        self.recording = False
        self.muted = False         # emergency kill switch: silence the output

        # Output safety (see the constants at the top of this file).
        self._trim = bank_trim(self.synth_name)
        self._drive_live = self.synth_name in drive_fx.BANKS   # audio thread's copy
        self.master = master_amp(DEFAULT_MASTER_PERCENT)   # target, set by the GUI
        self._master_now = self.master                     # what the last block ended on

        # Live parameter targets (0..1) — the automation and UI write these.
        # Seeded from the active bank's per-synth defaults just below.
        self.param_targets = {"gain": 0.8, "brightness": 0.7, "reverb": 0.15,
                              "drive": 0.0, "bits": 0.85, "sustain": 0.6}
        self._apply_synth_defaults()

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

        # Times the sound card ran dry because a block was late (dropouts).
        self.underruns = 0

        # Recorded blocks taken off the queue, kept until they are written.
        self._take = []

        # No output device (or one that will not open) must not stop the app
        # from starting: the window still opens, with no sound, and
        # `audio_error` says why. Opening and starting can each fail.
        self.stream = None
        self.audio_error = ""
        try:
            stream = sd.OutputStream(
                samplerate=self.sr, blocksize=self.block, channels=self.ch,
                dtype="float32", callback=self._callback,
            )
            stream.start()
            self.stream = stream
        except Exception as exc:
            self.audio_error = str(exc) or type(exc).__name__

    # -- command plumbing (called from the GUI thread) --------------------
    def _push(self, kind, payload=None):
        self.q_cmd.put((kind, payload))

    def pluck(self, string, velocity=1.0):
        self._push("pluck", (int(string), float(velocity)))

    def set_chord(self, root_midi, quality="maj"):
        self._push("chord", (int(root_midi), str(quality)))

    def set_tuning(self, midi_notes):
        """Set the open-string tuning. Records it as the persistent baseline
        (so it survives chord overrides and synth swaps) and applies it now."""
        self.tuning = [int(m) for m in midi_notes]
        self._push("tuning", list(self.tuning))

    def restore_tuning(self):
        """Drop any chord override and return the strings to the open tuning."""
        self._push("tuning", list(self.tuning))

    def set_bend(self, semitones):
        self._push("bend", float(semitones))

    def set_param(self, name, value):
        self._push("param", (str(name), float(value)))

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

    def lane_default(self, name):
        """The current voice bank's own resting value for a lane."""
        defaults = getattr(self.SYNTHS[self.synth_name], "DEFAULTS", {})
        if name in defaults:
            return float(defaults[name])
        lane = self.automation.lanes.get(name)
        return lane.default if lane is not None else 0.5

    def set_lane_rest(self, name, value):
        """Set a lane's resting value: what the parameter is now, and what an
        undrawn lane holds while Play is on. A drawn lane still overrides it."""
        value = float(np.clip(value, 0.0, 1.0))
        lane = self.automation.lanes.get(name)
        if lane is not None:
            lane.default = value           # at once, for the GUI
        # ...and again through the queue, so that it lands after a voice-bank
        # swap that is still waiting there (a swap resets every lane to the
        # new bank's defaults when the audio thread carries it out).
        self._push("rest", (str(name), value, True))

    def restore_lane_rests(self, rests):
        """Put back lanes' resting values from a loaded session, without
        touching the live parameter values (the session restores those)."""
        for name, value in dict(rests).items():
            self._push("rest", (str(name), float(np.clip(value, 0.0, 1.0)), False))

    def set_synth(self, name):
        """Swap the voice bank. The instance is built on the GUI thread and
        handed to the audio thread through the queue (it isn't audible until
        the callback installs it, so this is race-free)."""
        if name not in self.SYNTHS:
            return False
        inst = self.SYNTHS[name](samplerate=self.sr, n=self.n_strings)
        inst.set_tuning(list(self.synth.base))     # keep the current fretting
        if hasattr(inst, "set_warble"):
            inst.set_warble(self.warble_on)
        self.synth_name = name
        # The trim travels with the instance so the audio thread switches
        # both in the same block.
        self._push("synth", (inst, bank_trim(name), name in drive_fx.BANKS))
        return True

    def set_warble(self, on: bool):
        self.warble_on = bool(on)
        self._push("warble", self.warble_on)

    def damp_all(self):
        """Choke every ringing string (the banks decide what dying means:
        instant for strings/bitstring, quantum evaporation for the koto)."""
        self._push("damp", None)

    # -- transport --------------------------------------------------------
    def play(self, on: bool):
        self.automation.playing = bool(on)

    def start_record(self):
        """Begin a new take. Anything recorded before and never saved is
        dropped, so it cannot end up at the front of this one."""
        self.discard_take()
        self.recording = True

    def stop_record(self):
        self.recording = False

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

    def _apply_synth_defaults(self):
        """Seed the live params and the empty automation lanes' resting values
        from the active bank's DEFAULTS, so each synth sounds sane out of the
        box. Drawn lanes keep their curves (default only affects empty lanes);
        a playing envelope overwrites the live value each block regardless."""
        defaults = getattr(type(self.synth), "DEFAULTS", None)
        if not defaults:
            return
        for name, val in defaults.items():
            self.param_targets[name] = float(val)
            lane = self.automation.lanes.get(name)
            if lane is not None:
                lane.default = float(val)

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
    def _apply_commands(self, muted=False):
        try:
            while True:
                kind, payload = self.q_cmd.get_nowait()
                if kind == "pluck":
                    if muted:
                        continue           # the kill switch is down: not played
                    i, vel = payload
                    self.synth.pluck(i, vel, brightness=self.param_targets["brightness"])
                elif kind == "kill":
                    # A silent bank of the same kind, keeping the tuning,
                    # fretting and bend of the one it replaces.
                    old = self.synth
                    if type(payload) is type(old):
                        payload.set_tuning(list(old.base))
                        payload.set_bend(old.bend)
                        if hasattr(payload, "set_warble"):
                            payload.set_warble(self.warble_on)
                        self.synth = payload
                    elif hasattr(old, "damp_all"):   # the bank changed meanwhile
                        old.damp_all()
                    self.overdrive.reset()
                    self.reverb.reset()
                elif kind == "chord":
                    self.synth.set_chord(*payload)
                elif kind == "tuning":
                    self.synth.set_tuning(payload)
                elif kind == "bend":
                    self.synth.set_bend(payload)
                elif kind == "param":
                    name, value = payload
                    self.param_targets[name] = float(np.clip(value, 0.0, 1.0))
                elif kind == "synth":
                    self.synth, self._trim, self._drive_live = payload
                    self.overdrive.reset()
                    self._apply_synth_defaults()   # sane resting values per bank
                elif kind == "rest":
                    name, value, live = payload
                    lane = self.automation.lanes.get(name)
                    if lane is not None:
                        lane.default = value
                    if live:
                        self.param_targets[name] = value
                elif kind == "drive":
                    self.overdrive.tuning = payload
                elif kind == "warble":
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
        except queue.Empty:
            pass

    def _callback(self, outdata, frames, time, status):
        if status is not None and getattr(status, "output_underflow", False):
            self.underruns += 1
        muted = self.muted                 # one read, the same for the whole block
        self._apply_commands(muted)

        # Advance the playhead and let drawn envelopes drive live parameters.
        self.automation.advance(frames / self.sr)
        if self.automation.playing:
            for name, val in self.automation.sample_all().items():
                if name in self.param_targets:
                    self.param_targets[name] = val

        # Continuous timbre params flow to the voice bank every block (the
        # Bitstring's lattice depth / tone / sustain are live, not pluck-time).
        pt = self.param_targets
        if hasattr(self.synth, "set_params"):
            self.synth.set_params(brightness=pt["brightness"], bits=pt["bits"],
                                  sustain=pt["sustain"])

        mono = self.synth.render(frames)

        if self.board is not None:
            mono = self.board(mono.reshape(-1, 1), self.sr, reset=False).reshape(-1)

        # The bank trim goes ahead of the FX chain so every bank reaches it
        # at a comparable level.
        mono = np.nan_to_num(np.asarray(mono, dtype=np.float64),
                             nan=0.0, posinf=0.0, neginf=0.0) * self._trim
        np.clip(mono, -FX_INPUT_LIMIT, FX_INPUT_LIMIT, out=mono)
        if self._drive_live and pt["drive"] > 0.0:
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
        if self.recording:
            try:
                self.q_rec.put_nowait(stereo.copy())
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

    # -- rendering out ----------------------------------------------------
    def _collect_take(self):
        try:
            while True:
                self._take.append(self.q_rec.get_nowait())
        except queue.Empty:
            pass

    def has_take(self):
        """Whether there is recorded audio that has not been written yet."""
        self._collect_take()
        return bool(self._take)

    def discard_take(self):
        self._collect_take()
        self._take = []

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
        self._take = []
        return True

    def close(self):
        if self.stream is None:
            return
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass
