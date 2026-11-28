# onepole.py
"""A one-pole low-pass, y[n] = (1-p)*x[n] + p*y[n-1], run over a whole block
at once instead of a sample at a time.

Over one block the filter's output is two things added together: the block's
own input convolved with the filter's impulse response, and whatever the
filter was still holding from earlier (its last output, ringing out as
p, p^2, p^3...). Both are plain array operations, so the result is the same
as the per-sample recursion to rounding error, without a Python loop.

The effects (reverb.py, overdrive.py) build the two arrays once per setting
with `kernel`, and call `lowpass_block` per block with the state they keep.
"""
import math

import numpy as np


def pole_for(cutoff_hz, samplerate):
    """The pole `p` that puts the filter's corner at `cutoff_hz`."""
    return math.exp(-2.0 * math.pi * float(cutoff_hz) / float(samplerate))


def kernel(pole, max_len):
    """(impulse response, ring-out of a leftover y[-1]) for pole `p`, each cut
    where it has fallen below rounding error or at `max_len` samples, which
    must be at least the longest block passed to `lowpass_block`."""
    if pole <= 0.0:
        return np.array([1.0]), np.zeros(0)
    length = min(int(max_len), int(math.ceil(math.log(1e-16) / math.log(pole))) + 1)
    k = np.arange(length)
    return (1.0 - pole) * pole ** k, pole ** (k + 1.0)


def lowpass_block(x, kern, ringout, state):
    """Filter block `x`. `state` is the previous output sample (0.0 at the
    start); the caller keeps the last sample of the result as the next one."""
    m = x.shape[0]
    if kern.shape[0] > 1:
        y = np.convolve(x, kern[:m])[:m]        # taps past m cannot reach y[:m]
    else:
        y = x * kern[0]
    k = min(m, ringout.shape[0])
    if k and state != 0.0:
        y[:k] += state * ringout[:k]
    return y
