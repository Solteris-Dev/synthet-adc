# synth.py
"""The sound source: a small bank of plucked-string voices.

Design goals
------------
* Real-time safe in *pure NumPy* — every voice renders a whole block with
  vectorised ops, no per-sample Python loops, so the audio callback stays cheap.
* Instrument-like — each "string" is an oscillator with a fast attack and an
  exponential decay (a plucked/picked shape), re-pitchable with optional glide.

A `StringSynth` owns N voices (6 by default = a guitar). "Strumming" plucks
individual strings; "pitch" re-frets every string to a chord or bends them all.
The audio engine drives it from its callback via a lock-free command queue.
"""
from __future__ import annotations  # keeps `float | None` annotations 3.9-safe

import numpy as np

# --- music theory helpers ---------------------------------------------------

# Standard guitar tuning as MIDI note numbers: E2 A2 D3 G3 B3 E4
STANDARD_TUNING = [40, 45, 50, 55, 59, 64]

# The chord types, each as a stack of semitone offsets from the root. What
# the instrument takes from a stack is its notes (see chord_tones): a chord
# is the shape those notes make in standard tuning (see chord_shape), held
# on whatever the strings are tuned to (see fret_chord), not laid out in
# this order. (chord_voicing still lays it out so, for code that wants a
# fixed set of notes.)
CHORD_SHAPES = {
    "maj":  [0, 7, 12, 16, 19, 24],
    "min":  [0, 7, 12, 15, 19, 24],
    "7":    [0, 7, 10, 16, 19, 22],
    "maj7": [0, 7, 11, 16, 19, 23],
    "sus2": [0, 7, 12, 14, 19, 24],
    "sus4": [0, 7, 12, 17, 19, 24],
    "5":    [0, 7, 12, 19, 24, 31],  # power chord, spread wide
}

# Major scale degrees (semitones) for mapping keyboard "pitch" keys to roots.
MAJOR_SCALE = [0, 2, 4, 5, 7, 9, 11, 12]

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(midi: int) -> str:
    """MIDI note number -> scientific pitch name, e.g. 40 -> 'E2'."""
    return f"{NOTE_NAMES[int(midi) % 12]}{int(midi) // 12 - 1}"


def midi_to_hz(note: float) -> float:
    """Convert a (possibly fractional) MIDI note number to frequency in Hz."""
    return 440.0 * (2.0 ** ((note - 69.0) / 12.0))


def chord_voicing(root_midi: int, quality: str = "maj", n: int = 6):
    """Return `n` MIDI notes voicing `quality` on `root_midi`, low -> high."""
    shape = CHORD_SHAPES.get(quality, CHORD_SHAPES["maj"])
    return [root_midi + shape[i % len(shape)] for i in range(n)]


def chord_tones(quality: str = "maj"):
    """The notes of a chord type, as semitones above its root within one
    octave: major is [0, 4, 7]."""
    shape = CHORD_SHAPES.get(quality, CHORD_SHAPES["maj"])
    return sorted({offset % 12 for offset in shape})


def nearest_chord_notes(open_notes, root_midi: int, quality: str = "maj"):
    """Each of `open_notes` moved up to the nearest note of the chord at or
    above it (a string cannot go below its open note). Only which notes the
    chord has matters, not the octave of `root_midi`."""
    tones = {(int(root_midi) + tone) % 12 for tone in chord_tones(quality)}
    return [int(note) + next(k for k in range(12) if (int(note) + k) % 12 in tones)
            for note in open_notes]


def chord_shape(root_midi: int, quality: str = "maj", n: int = 6):
    """A chord's shape: the fret each of `n` strings is held at when the
    chord is played in standard tuning, lowest string first.

    Each string is on the nearest note of the chord at or above its open
    note, which gives the shapes guitarists play: E major is 0 2 2 1 0 0,
    G major 3 2 0 0 0 3 and E7 0 2 0 1 0 0. The lowest string takes the
    nearest chord note like the others, which is not always the root.
    Strings past the sixth count as tuned a fourth apart."""
    six = len(STANDARD_TUNING)
    strings = [STANDARD_TUNING[i] if i < six else STANDARD_TUNING[-1] + 5 * (i - six + 1)
               for i in range(n)]
    return [note - string
            for note, string in zip(nearest_chord_notes(strings, root_midi, quality), strings)]


def fret_chord(open_notes, root_midi: int, quality: str = "maj", fit: bool = False):
    """A chord on strings tuned to `open_notes`: the shape it has in
    standard tuning (see chord_shape), held on these strings, as by a
    player who keeps the fingering they know. Returns one MIDI note per
    string.

    In standard tuning that is the chord itself. In another tuning each
    string plays as far from its standard note as it is tuned from it: E7
    on Drop D is D B D G# B E, the low string a tone lower. So the notes
    are not always those of the chord named: G major's shape on open G is
    F A D G B F.

    With `fit` it is the other way round: each string goes to the nearest
    note of the named chord at or above its open note (see
    nearest_chord_notes), so the chord is always the one named and the
    fingering follows the tuning. In standard tuning the two are the same."""
    open_notes = [int(note) for note in open_notes]
    if fit:
        fretted = nearest_chord_notes(open_notes, root_midi, quality)
    else:
        shape = chord_shape(root_midi, quality, len(open_notes))
        fretted = [note + fret for note, fret in zip(open_notes, shape)]
    return [note if note <= 127 else note - 12 for note in fretted]


# --- synthesis --------------------------------------------------------------

class Voice:
    """One monophonic string: an oscillator + plucked amplitude envelope.

    The waveform crossfades sine <-> saw by `brightness` (0 = dark/mellow,
    1 = bright/twangy), which is a cheap, alias-friendly stand-in for a real
    pick-position/tone control.
    """

    def __init__(self, samplerate=48000):
        self.sr = float(samplerate)
        self.freq = 110.0
        self.target_freq = 110.0
        self.glide = 0.0            # seconds to reach target_freq (0 = instant)
        self.phase = 0.0            # normalised [0, 1)
        self.decay = 5.0            # exponential decay rate (1/sec); higher = shorter
        self.attack_samples = max(1, int(0.003 * self.sr))  # ~3 ms click-free attack
        self.vel = 0.0             # velocity of the current pluck
        self.brightness = 0.7
        self.age = 0               # samples since the last pluck
        self.active = False
        self.released = False      # let go (see release): dying fast, whatever the sustain
        self._kept_decay = self.decay

    # A note that is let go (a MIDI key coming up) dies at this rate, 1/sec:
    # gone in about 80 ms.
    RELEASE_RATE = 60.0

    # -- control ----------------------------------------------------------
    def set_freq(self, hz: float, glide: float = 0.0):
        self.target_freq = max(1.0, float(hz))
        self.glide = max(0.0, float(glide))
        if self.glide <= 0.0:
            self.freq = self.target_freq

    def set_decay(self, decay: float):
        """The decay rate the sustain asks for. A note that has been let go
        keeps dying at its own rate; the next pluck takes this one."""
        if self.released:
            self._kept_decay = float(decay)
        else:
            self.decay = float(decay)

    def release(self):
        """Let the note go: it dies away from the level it has now, with no
        step, at RELEASE_RATE. The next pluck is an ordinary note again."""
        if not self.active or self.released:
            return
        level = float(self._envelope(np.array([self.age]))[0])
        self._kept_decay = self.decay
        self.vel = level
        self.age = self.attack_samples     # the start of the tail, at `vel`
        self.decay = self.RELEASE_RATE
        self.released = True

    def pluck(self, velocity: float = 1.0, brightness: float | None = None):
        if self.released:
            self.decay = self._kept_decay
            self.released = False
        self.vel = float(np.clip(velocity, 0.0, 1.0))
        if brightness is not None:
            self.brightness = float(np.clip(brightness, 0.0, 1.0))
        self.age = 0
        self.active = self.vel > 1e-4

    # -- render -----------------------------------------------------------
    def _advance_freq(self, frames: int):
        if self.freq != self.target_freq and self.glide > 0.0:
            alpha = min(1.0, (frames / self.sr) / self.glide)
            self.freq += (self.target_freq - self.freq) * alpha
            if abs(self.freq - self.target_freq) < 1e-3:
                self.freq = self.target_freq

    def _envelope(self, ages: np.ndarray) -> np.ndarray:
        att = self.attack_samples
        decay_tail = np.exp(-self.decay * np.maximum(0, ages - att) / self.sr)
        env = np.where(ages < att, ages / att, decay_tail)
        return self.vel * env.astype(np.float32)

    def render(self, frames: int) -> np.ndarray:
        if not self.active:
            return np.zeros(frames, dtype=np.float32)
        self._advance_freq(frames)

        n = np.arange(frames)
        inc = self.freq / self.sr
        ph = self.phase + inc * n
        sine = np.sin(2.0 * np.pi * ph)
        saw = 2.0 * (ph - np.floor(ph + 0.5))          # naive saw in [-1, 1]
        b = self.brightness
        wave = ((1.0 - b) * sine + b * saw).astype(np.float32)

        env = self._envelope(self.age + n)
        self.phase = float((self.phase + inc * frames) % 1.0)
        self.age += frames

        # Retire the voice once it has decayed below the noise floor.
        tail = self.vel * np.exp(-self.decay * max(0, self.age - self.attack_samples) / self.sr)
        if self.age > self.attack_samples and tail < 1e-4:
            self.active = False

        return wave * env


class StringSynth:
    """A bank of `n` string voices with tuning / chord / bend control."""

    # Sane resting values for the automation lanes (0..1). `bits` is inert
    # for a real string; a little reverb suits its natural tone, and this is
    # the one bank the overdrive runs on, so it gets a touch of drive.
    DEFAULTS = {"gain": 0.80, "brightness": 0.60, "reverb": 0.22,
                "drive": 0.25, "bits": 0.50, "sustain": 0.55, "snarl": 0.50}
    # Lanes that do nothing on this bank; the GUI takes their buttons away.
    IDLE_LANES = ("bits", "snarl")

    def __init__(self, samplerate=48000, n=6, tuning=None):
        self.sr = samplerate
        self.n = n
        self.voices = [Voice(samplerate) for _ in range(n)]
        self.base = list((tuning or STANDARD_TUNING)[:n])
        if len(self.base) < n:                          # pad if fewer than n given
            self.base += [self.base[-1] + 5] * (n - len(self.base))
        self.bend = 0.0            # global pitch bend in semitones
        # Three notes a string: `open` is what it is tuned to, `base` what
        # it plays when it is plucked (its open note, or the note a chord
        # frets it at), and `_held` the note it is on now. The last two
        # differ for a string that is ringing out an older note (see
        # set_chord).
        self.open = list(self.base)
        self._held = list(self.base)
        self._apply_pitch()

    # -- pitch ------------------------------------------------------------
    def _apply_pitch(self, glide: float = 0.0):
        for v, m in zip(self.voices, self._held):
            v.set_freq(midi_to_hz(m + self.bend), glide=glide)

    def _fret(self, notes, glide, ring_out):
        self.base = list(notes)[: self.n]
        for i, note in enumerate(self.base):
            if not (ring_out and self.voices[i].active):
                self._held[i] = note
        self._apply_pitch(glide)

    def set_tuning(self, midi_notes, glide: float = 0.02):
        """Tune the open strings. Any chord is let go of, and it takes
        effect at once, ringing strings included."""
        self.open = list(midi_notes)[: self.n]
        self._fret(self.open, glide, False)

    def set_chord(self, root_midi: int, quality: str = "maj", glide: float = 0.03,
                  ring_out: bool = False, fit: bool = False):
        """Fret a chord on the open tuning: the shape the chord has in
        standard tuning, held on these strings (see fret_chord). With
        `ring_out`, a string that is ringing keeps the note it has and takes
        its new one when it is next plucked; without, every string goes to
        its new note now (ringing ones bend into it). With `fit`, each
        string goes to the nearest note of the named chord instead of
        keeping the standard fingering (see fret_chord)."""
        self._fret(fret_chord(self.open, root_midi, quality, fit), glide, ring_out)

    def open_strings(self, glide: float = 0.03, ring_out: bool = False):
        """Let go of the chord: every string back to its open note. With
        `ring_out`, as for a chord (see set_chord)."""
        self._fret(self.open, glide, ring_out)

    def set_bend(self, semitones: float, glide: float = 0.01):
        """Continuous pitch (mouse-as-pitch): slide every string together."""
        self.bend = float(semitones)
        self._apply_pitch(glide)

    # -- live params (same protocol as bitstring.BitStringSynth) ----------
    def set_params(self, brightness=None, bits=None, sustain=None, snarl=None):
        """`sustain` maps to pluck decay rate; `bits` has no meaning for a
        physical string and is ignored, as is `snarl` (the Modulo Koto's);
        `brightness` is applied per-pluck by the engine, so it needs no
        handling here."""
        if sustain is not None:
            decay = 12.0 * (1.0 - float(np.clip(sustain, 0.0, 1.0))) + 0.5
            for v in self.voices:
                v.set_decay(decay)

    # -- articulation -----------------------------------------------------
    def pluck(self, string: int, velocity: float = 1.0, brightness: float | None = None,
              burst: bool = True, note: int | None = None):
        """`burst` is for the Modulo Koto (see there); it means nothing here.
        With `note` (a MIDI key) the string sounds that note for this pluck,
        whatever it is tuned or fretted to; its own note is not changed, and
        the next pluck without one puts it back."""
        if 0 <= string < self.n:
            if note is not None:
                self._held[string] = int(note)
                self.voices[string].set_freq(midi_to_hz(note + self.bend), glide=0.0)
            elif string < len(self.base) and self._held[string] != self.base[string]:
                # It was ringing out an older note: this pluck is its new one.
                self._held[string] = self.base[string]
                self.voices[string].set_freq(
                    midi_to_hz(self.base[string] + self.bend), glide=0.0)
            self.voices[string].pluck(velocity, brightness)

    def release(self, string: int):
        """Let one string's note go (a MIDI key coming up): it dies away
        quickly, without a click."""
        if 0 <= string < self.n:
            self.voices[string].release()

    def damp_all(self):
        """Choke every ringing string dead."""
        for v in self.voices:
            v.vel = 0.0
            v.active = False

    # -- render -----------------------------------------------------------
    def render(self, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        for v in self.voices:
            out += v.render(frames)
        # Soft headroom so a full 6-string strum can't clip hard.
        return out * (0.9 / self.n)
