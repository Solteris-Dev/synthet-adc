# reverb.py
"""The built-in reverb: a multi-channel diffuser feeding a feedback delay loop.

The structure follows Geraint Luff's "Let's Write A Reverb" (Signalsmith Audio,
ADC 2021: https://signalsmith-audio.co.uk/writing/2021/lets-write-a-reverb/).
The code is our own, written from that description:

    mono in -> low cut -> pre-delay -> split to 8 channels
        -> 4 diffusion steps, each: per-channel delay, shuffle + polarity
           flips, Hadamard mix                      (turns one echo into 4096)
        -> feedback loop: 8 delays of 100-200 ms, damping, Householder mix
    stereo out = early (the diffuser's output) + late (the loop's output)

Why it suits this app: nothing in it is a short recursive loop. The diffuser
is feed-forward, and the feedback delays are far longer than an audio block,
so a whole block is computed with array operations, the same way the voice
banks are. The damping filters are the only recursion, and they are run
exactly over a block (see `_lowpass_block`). `tests/test_core.py` checks the
block version against a naive per-sample one.

The delay jitter, channel shuffles and polarity flips are fixed tables rather
than random draws, so the reverb sounds the same on every machine and run.

Pure NumPy, no Qt and no audio device.
"""
from __future__ import annotations  # keeps `float | None` annotations 3.9-safe

import math

import numpy as np

CHANNELS = 8
STEPS = 4

# name: (default, minimum, maximum, unit, label, tooltip). Defaults are a
# starting point chosen by measurement, not by ear.
PARAMS = {
    "decay": (1.6, 0.2, 12.0, "s", "Decay",
              "Time for the tail to fade by 60 dB."),
    "size": (1.0, 0.3, 2.0, "x", "Size",
             "Scales the loop delays (100-200 ms at 1.0). Bigger = a larger, "
             "slower-building space. Moving it while sound rings can click."),
    "diffusion": (80.0, 0.0, 200.0, "ms", "Diffusion",
                  "Length of the longest of the four diffusion steps; each "
                  "earlier step is half as long. Longer = smoother, but "
                  "plucks smear. Moving it while sound rings can click."),
    "predelay": (0.0, 0.0, 200.0, "ms", "Pre-delay",
                 "Gap between the dry sound and the reverb."),
    "damping": (0.5, 0.0, 1.0, "", "Damping",
                "How much faster the highs die than the lows. 0 = all "
                "frequencies decay together."),
    "low_cut": (120.0, 20.0, 1000.0, "Hz", "Low cut",
                "Keeps bass out of the reverb so it does not turn to mud."),
    "early": (0.5, 0.0, 1.0, "", "Early",
              "Level of the early cluster (the diffuser's own output) next "
              "to the tail. 0 = tail only, which starts 100-200 ms late."),
    "level": (-6.0, -30.0, 6.0, "dB", "Level",
              "Wet level when the reverb lane is at the top."),
    "width": (1.0, 0.0, 1.0, "", "Width",
              "Stereo width of the reverb. 0 = mono."),
}
DEFAULTS = {name: spec[0] for name, spec in PARAMS.items()}

# Longest damping pole. Past this the filter is so dark it is close to
# silence, and its exact block kernel gets long (slow).
_MAX_POLE = 0.9
_MAX_CHUNK = 1024               # blocks longer than this are done in pieces
_SILENT_IN = 1e-9               # input below this counts as silence
_SILENT_TANK = 1e-6             # -120 dB: the tail is over

# Where in its eighth of the range each channel's diffusion delay falls
# (0..1), per step; which channel each one is shuffled to; and which are
# inverted. Generated once and pasted, see the module docstring.
_JITTER = np.array((
    (0.369, 0.160, 0.486, 0.321, 0.938, 0.203, 0.645, 0.754),
    (0.411, 0.530, 0.145, 0.315, 0.909, 0.131, 0.375, 0.170),
    (0.733, 0.883, 0.563, 0.561, 0.951, 0.153, 0.386, 0.621),
    (0.636, 0.095, 0.571, 0.095, 0.109, 0.904, 0.366, 0.190),
))
_SHUFFLE = np.array((
    (5, 4, 1, 7, 6, 2, 3, 0),
    (4, 3, 7, 1, 2, 5, 6, 0),
    (4, 0, 2, 3, 1, 7, 5, 6),
    (0, 4, 5, 2, 7, 6, 3, 1),
))
_POLARITY = np.array((
    (+1, -1, +1, +1, +1, +1, -1, -1),
    (-1, +1, +1, +1, -1, +1, +1, -1),
    (+1, -1, -1, -1, +1, -1, +1, +1),
    (+1, -1, +1, -1, -1, -1, -1, +1),
), dtype=np.float64)

_H2 = np.array(((1.0, 1.0), (1.0, -1.0)))
HADAMARD = np.kron(np.kron(_H2, _H2), _H2) / math.sqrt(CHANNELS)   # orthogonal
_ROWS = np.arange(CHANNELS)[:, None]


def clamp_param(name, value):
    _default, lo, hi = PARAMS[name][:3]
    return float(min(hi, max(lo, float(value))))


def _pow2_at_least(n):
    return 1 << max(1, int(n - 1).bit_length())


def _kernel(pole):
    """For the low-pass y[n] = (1-p)*x[n] + p*y[n-1]: its impulse response,
    and how a leftover y[-1] rings out, both cut where they have fallen below
    rounding error (or at the longest chunk)."""
    if pole <= 0.0:
        return np.array([1.0]), np.zeros(0)
    length = min(_MAX_CHUNK, int(math.ceil(math.log(1e-16) / math.log(pole))) + 1)
    k = np.arange(length)
    return (1.0 - pole) * pole ** k, pole ** (k + 1.0)


def _lowpass_block(x, kernel, ringout, state):
    """A one-pole low-pass over a whole block, exactly. The block's own part
    is a convolution with the filter's impulse response; the filter's memory
    from before the block adds `state` (the previous output sample) times
    `ringout`. The caller keeps the last output sample as the next `state`."""
    m = x.shape[0]
    if kernel.shape[0] > 1:
        y = np.convolve(x, kernel[:m])[:m]      # taps past m cannot reach y[:m]
    else:
        y = x * kernel[0]
    k = min(m, ringout.shape[0])
    if k and state != 0.0:
        y[:k] += state * ringout[:k]
    return y


class Tuning:
    """Everything `Reverb` needs that follows from the parameters. Built on
    the GUI thread by `derive` and handed to the audio thread whole, so the
    audio thread never sees a half-updated set."""
    __slots__ = ("params", "predelay", "lc_kernel", "lc_ringout", "dif_delay",
                 "loop_delay", "gain", "damp_kernel", "damp_ringout", "chunk",
                 "memory", "early", "wet", "width")


def derive(samplerate, params=None):
    """Turn user-facing parameters into delays, gains and filter kernels."""
    p = dict(DEFAULTS)
    for name, value in (params or {}).items():
        if name in PARAMS:
            p[name] = clamp_param(name, value)
    sr = float(samplerate)
    t = Tuning()
    t.params = p
    t.predelay = int(round(p["predelay"] * sr / 1000.0))

    lc_pole = math.exp(-2.0 * math.pi * p["low_cut"] / sr)
    t.lc_kernel, t.lc_ringout = _kernel(lc_pole)

    # Diffusion: step s spans diffusion / 2**(STEPS-1-s) ms; each channel gets
    # one delay inside its own eighth of that span.
    spans = p["diffusion"] / 2.0 ** (STEPS - 1 - np.arange(STEPS))        # ms
    slots = (np.arange(CHANNELS)[None, :] + _JITTER) / CHANNELS
    t.dif_delay = np.rint(spans[:, None] * slots * sr / 1000.0).astype(np.int64)

    # Feedback loop: 100 ms .. just under 200 ms, evenly spaced in pitch.
    loop_ms = 100.0 * 2.0 ** (np.arange(CHANNELS) / CHANNELS) * p["size"]
    t.loop_delay = np.maximum(1, np.rint(loop_ms * sr / 1000.0)).astype(np.int64)

    # Each pass round the loop loses just enough for a 60 dB fall in `decay`
    # seconds. Damping makes the top of the spectrum fall `ratio` times
    # sooner: the low-pass has gain 1 at DC and (1-p)/(1+p) at Nyquist, so
    # p is chosen to make that g**(1/ratio - 1).
    g = 10.0 ** (-3.0 * t.loop_delay / (sr * p["decay"]))
    ratio = 1.0 - 0.9 * p["damping"]
    r = g ** (1.0 / ratio - 1.0)
    poles = np.minimum(_MAX_POLE, (1.0 - r) / (1.0 + r))
    t.gain = g
    t.damp_kernel, t.damp_ringout = [], []
    for c in range(CHANNELS):
        kernel, ringout = _kernel(float(poles[c]))
        t.damp_kernel.append(kernel)
        t.damp_ringout.append(ringout)

    t.chunk = int(min(_MAX_CHUNK, t.loop_delay.min()))
    t.memory = int(t.predelay + t.dif_delay.max(axis=1).sum()
                   + t.loop_delay.max() + _MAX_CHUNK)
    t.early = p["early"]
    t.wet = 10.0 ** (p["level"] / 20.0)
    t.width = p["width"]
    return t


class Reverb:
    def __init__(self, samplerate=48000, params=None):
        self.sr = int(samplerate)
        self.tuning = derive(self.sr, params)
        longest = _MAX_CHUNK + 1

        def ring(max_ms):
            return _pow2_at_least(int(max_ms * self.sr / 1000.0) + longest)

        self._pre = np.zeros(ring(PARAMS["predelay"][2]))
        self._dif = np.zeros((STEPS, CHANNELS, ring(PARAMS["diffusion"][2])))
        self._loop = np.zeros((CHANNELS, ring(200.0 * PARAMS["size"][2])))
        self._ar = np.arange(_MAX_CHUNK)
        self.reset()

    def reset(self):
        self._pre[:] = 0.0
        self._dif[:] = 0.0
        self._loop[:] = 0.0
        self._w = 0                              # shared write position
        self._lc_state = 0.0
        self._damp_state = np.zeros(CHANNELS)
        self._quiet = self.tuning.memory         # samples of silence so far
        self.idle = True                         # True while the tank is bypassed

    def process(self, x, wet=1.0):
        """Mono block `x` (n,) -> stereo (n, 2): the dry signal on both sides
        plus `wet` (0..1, the reverb lane) times the reverb."""
        x = np.asarray(x, dtype=np.float64)
        n = x.shape[0]
        out = np.empty((n, 2))
        out[:, 0] = x
        out[:, 1] = x
        if n == 0:
            return out
        t = self.tuning
        silent_in = float(np.max(np.abs(x))) <= _SILENT_IN
        # Once the input has been silent, and the tank below -120 dB, for as
        # long as the reverb can remember, stop computing. What is left in
        # the buffers is inaudible and far from denormal range.
        if silent_in and self._quiet >= t.memory:
            self.idle = True
            return out
        self.idle = False
        scale = float(wet) * t.wet
        activity = 0.0
        pos = 0
        while pos < n:
            m = min(n - pos, t.chunk)
            rev, level = self._block(x[pos:pos + m], t)
            if scale:
                out[pos:pos + m, 0] += scale * rev[0]
                out[pos:pos + m, 1] += scale * rev[1]
            activity = max(activity, level)
            pos += m
        if silent_in and activity < _SILENT_TANK:
            self._quiet += n
        else:
            self._quiet = 0
        return out

    def _block(self, x, t):
        m = x.shape[0]
        ar = self._ar[:m]
        w = self._w

        # Low cut: subtract a one-pole low-pass from the signal.
        low = _lowpass_block(x, t.lc_kernel, t.lc_ringout, self._lc_state)
        self._lc_state = float(low[-1])
        u = x - low

        # Pre-delay. Writing before reading makes any delay >= 0 work, even
        # one shorter than the block.
        mask = self._pre.shape[0] - 1
        self._pre[(w + ar) & mask] = u
        if t.predelay:
            u = self._pre[(w - t.predelay + ar) & mask]

        # Diffusion: the same signal on all channels becomes a dense cluster.
        v = np.repeat(u[None, :], CHANNELS, axis=0)
        mask = self._dif.shape[2] - 1
        for s in range(STEPS):
            buf = self._dif[s]
            buf[:, (w + ar) & mask] = v
            v = buf[_ROWS, (w - t.dif_delay[s][:, None] + ar[None, :]) & mask]
            v = v[_SHUFFLE[s]] * _POLARITY[s][:, None]
            v = HADAMARD @ v

        # Feedback loop. Every delay is at least `m` long, so what comes out
        # of the delays during this block was all written in earlier blocks.
        mask = self._loop.shape[1] - 1
        delayed = self._loop[_ROWS, (w - t.loop_delay[:, None] + ar[None, :]) & mask]
        fed = np.empty_like(delayed)
        for c in range(CHANNELS):
            y = _lowpass_block(delayed[c], t.damp_kernel[c], t.damp_ringout[c],
                               self._damp_state[c])
            self._damp_state[c] = y[-1]
            fed[c] = y * t.gain[c]
        fed -= fed.sum(axis=0) * (2.0 / CHANNELS)          # Householder mix
        self._loop[:, (w + ar) & mask] = v + fed
        self._w = w + m

        # Down-mix. The diffuser's channels carry time-aligned echoes, so two
        # of them are taken as they are; the loop's are staggered, so they
        # are summed, even channels left and odd right.
        left = t.early * v[0] + 0.5 * delayed[0::2].sum(axis=0)
        right = t.early * v[1] + 0.5 * delayed[1::2].sum(axis=0)
        if t.width < 1.0:
            mid = 0.5 * (left + right)
            side = 0.5 * (left - right) * t.width
            left, right = mid + side, mid - side
        level = max(float(np.max(np.abs(v))), float(np.max(np.abs(delayed))))
        return (left, right), level
