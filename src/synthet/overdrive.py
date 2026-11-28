# overdrive.py
"""The built-in overdrive. It runs on the strings bank only (see BANKS).

    mono in -> split at `low_cut`
        lows:  left clean, so the bottom end stays tight
        highs: pre-gain -> tanh soft clip -> level match -> tone low-pass
    out = lows + shaped highs

How hard it is pushed is the `drive` envelope lane (0..1): the pre-gain rises
from 0 dB to the `drive` setting as the lane goes up. With the lane at 0 the
signal passes through untouched, sample for sample, and over the first part
of the lane's travel the effect fades in so that crossing zero cannot click.

There is no oversampling. Clipping makes harmonics above half the sample rate
that fold back as inharmonic fizz; on the mellow strings bank that is mild,
which is why the bitstring and koto banks (which alias by design) are left
out. The two filters are run exactly over a block (onepole.py), and
`tests/test_core.py` checks the block version against a per-sample one.

Pure NumPy, no Qt and no audio device.
"""
from __future__ import annotations  # keeps `float | None` annotations 3.9-safe

import numpy as np

from . import onepole

# The voice banks the overdrive runs on. On any other bank the engine never
# calls it, so that bank's sound is exactly what it was without it.
BANKS = ("strings",)

# name: (default, minimum, maximum, unit, label, tooltip). Defaults are a
# starting point chosen by measurement, not by ear.
PARAMS = {
    "drive": (24.0, 6.0, 42.0, "dB", "Drive",
              "Gain into the clipper when the drive lane is at the top."),
    "tone": (5000.0, 800.0, 16000.0, "Hz", "Tone",
             "Low-pass after the clipper. Lower = darker, less fizz."),
    "low_cut": (60.0, 20.0, 800.0, "Hz", "Clean below",
                "Frequencies below this go round the clipper, so the low "
                "end stays tight instead of turning to mud."),
    "level": (0.0, -12.0, 12.0, "dB", "Level",
              "Output trim for the driven part."),
}
DEFAULTS = {name: spec[0] for name, spec in PARAMS.items()}

FADE = 0.15                     # lane travel over which the effect fades in
_MAX_CHUNK = 1024               # blocks longer than this are done in pieces

# Level match. Clipping turns quiet passages up far more than loud ones, so
# without this the overdrive would simply be louder. For each pre-gain (dB)
# this is the gain (dB) that brings a strum on the strings bank back to the
# loudness it had clean: measured as RMS over soft-to-hard strums of 1-6
# strings, at the default tone and low cut. Provisional, like levels.py.
_MAKEUP_AT_DB = np.array([0.0, 6.0, 12.0, 18.0, 24.0, 30.0, 36.0, 42.0])
_MAKEUP_DB = np.array([0.0, -6.0, -11.8, -17.3, -22.0, -25.5, -27.8, -29.5])


def clamp_param(name, value):
    _default, lo, hi = PARAMS[name][:3]
    return float(min(hi, max(lo, float(value))))


def makeup_db(pregain_db):
    return float(np.interp(pregain_db, _MAKEUP_AT_DB, _MAKEUP_DB))


class Tuning:
    """What `Overdrive` needs that follows from the parameters. Built on the
    GUI thread by `derive` and handed to the audio thread whole."""
    __slots__ = ("params", "drive_db", "level", "lc_kernel", "lc_ringout",
                 "tone_kernel", "tone_ringout")


def derive(samplerate, params=None):
    p = dict(DEFAULTS)
    for name, value in (params or {}).items():
        if name in PARAMS:
            p[name] = clamp_param(name, value)
    t = Tuning()
    t.params = p
    t.drive_db = p["drive"]
    t.level = 10.0 ** (p["level"] / 20.0)
    t.lc_kernel, t.lc_ringout = onepole.kernel(
        onepole.pole_for(p["low_cut"], samplerate), _MAX_CHUNK)
    t.tone_kernel, t.tone_ringout = onepole.kernel(
        onepole.pole_for(p["tone"], samplerate), _MAX_CHUNK)
    return t


class Overdrive:
    def __init__(self, samplerate=48000, params=None):
        self.sr = int(samplerate)
        self.tuning = derive(self.sr, params)
        self.reset()

    def reset(self):
        self._lc_state = 0.0
        self._tone_state = 0.0

    def process(self, x, amount):
        """Mono block `x` (n,) -> mono block, driven by `amount` (0..1, the
        drive lane). At 0 the input is returned as it is, and the filters
        forget what they held: left alone they would keep it for as long as
        the amount stayed at 0 and let it out, as a thump with nothing going
        in, when it was turned up again."""
        amount = float(min(1.0, max(0.0, amount)))
        if x.shape[0] == 0:
            return x
        if amount <= 0.0:
            self.reset()
            return x
        t = self.tuning
        pregain_db = amount * t.drive_db
        gain = 10.0 ** (pregain_db / 20.0)
        match = 10.0 ** (makeup_db(pregain_db) / 20.0) * t.level
        x = np.asarray(x, dtype=np.float64)
        wet = np.empty_like(x)
        for a in range(0, x.shape[0], _MAX_CHUNK):
            part = x[a:a + _MAX_CHUNK]
            low = onepole.lowpass_block(part, t.lc_kernel, t.lc_ringout, self._lc_state)
            self._lc_state = float(low[-1])
            shaped = np.tanh(gain * (part - low)) * match
            toned = onepole.lowpass_block(shaped, t.tone_kernel, t.tone_ringout,
                                          self._tone_state)
            self._tone_state = float(toned[-1])
            wet[a:a + _MAX_CHUNK] = low + toned
        mix = min(1.0, amount / FADE)
        return x + mix * (wet - x)
