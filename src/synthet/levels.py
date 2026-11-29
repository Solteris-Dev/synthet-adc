# levels.py
"""Output safety: the numbers and maths that keep the app from being too loud.

The audio engine runs three stages just before the sound card: a per-bank
level trim, a soft limiter, then the master volume. The master comes last so
it is a true ceiling: nothing a bank, a lane or a loaded session does can
exceed it. (Moving the master itself is faded over one block, about 5 ms, so
that it does not click; for that one block the level is on its way from the
old setting to the new.)

The numbers are provisional. They were chosen from measured levels (hard
strums of 1-6 strings, single and repeated, across the bits/sustain lanes),
not by ear, so tune them by listening.

Pure NumPy, no Qt and no audio device, so both the engine and the GUI can
import it.
"""
import numpy as np

# Cut applied to a bank that is much louder than the others, in dB. Measured
# worst-case RMS at full gain: strings -13 dBFS, modulokoto -14, bitstring -7.
# Only cuts, no boosts: a boost could push an unmeasured case past the others.
# (The koto's figure is from before its pluck was changed. A flat-out strum
# there used to wrap and come out about 5 dB under a medium-hard one; now it
# is as loud as the koto gets, which made the koto the loudest of the three
# at full tilt. Its 3 dB cut is the player's call, 2026-11-28: it keeps hard
# playing from leaning on the limiter, see below.)
BANK_TRIM_DB = {"bitstring": -6.0, "modulokoto": -3.0}

# Soft limiter: untouched below the knee, eased towards the ceiling above it.
# The knee sits above the loudest measured playing at each synth's own
# resting brightness (0.78: a repeated four-string strum on the koto at full
# gain, at the velocity where its plucks are tallest; the strings reach 0.52
# and the Bitstring 0.47), so ordinary playing is not reshaped; the limiter
# is for what goes past that. The koto's margin is thin, and
# tests/test_core.py fails if any bank's hard playing reaches the knee.
#
# Two things do go past it. Five or six koto strings struck together from
# the keys (7 strums all six in MOUSE_PITCH) reach about 1.0 at full gain, 0.83 at the
# koto's resting gain: nothing thins them. (The same strum from the mouse
# carries force, so it snarls, see modulokoto.py, and in a snarl one string
# is heard at a time: a quarter of that. Before the snarl answered to force,
# any five ringing strings were thinned so.) And with the koto's brightness
# turned down its
# pulses are narrow, and once the bank has taken the DC out of them they
# peak up to 1.75 times as high for the same loudness: 0.93 at brightness
# 0.3 and 1.02 at 0, for that same four-string strum. In both cases the
# limiter rounds the tips; the ceiling still holds, so this is a matter of
# tone, not of loudness. (Those figures are the bank's own, before its trim.
# The koto's trim of 3 dB, above, is there to bring them under the knee, or
# nearly: 1.0 becomes 0.71 and 1.02 becomes 0.72. It comes off everything
# the koto plays, its single notes too.)
LIMIT_KNEE = 0.8        # -1.9 dBFS
LIMIT_CEILING = 0.95    # -0.4 dBFS

# Master volume as shown on the 0-100 slider. 100 is full level, each step
# down is 0.4 dB, 0 is silence. The app starts at full level until the
# player picks one (the player's call, 2026-11-28: it started at 70, which
# is 12 dB down, as protection, and a newcomer could not hear it). The
# limiter is what stands between the loudest playing and the sound card: it
# holds every peak under LIMIT_CEILING. It does not make loud playing any
# quieter than that.
MASTER_DB_PER_STEP = 0.4
DEFAULT_MASTER_PERCENT = 100


def db_to_amp(db):
    return float(10.0 ** (db / 20.0))


def bank_trim(name):
    """Linear gain for a voice bank's level trim (1.0 when it has none)."""
    return db_to_amp(BANK_TRIM_DB.get(name, 0.0))


def master_db(percent):
    """Slider position (1-100) to dB. Position 0 is silence, see master_amp."""
    return (float(np.clip(percent, 0, 100)) - 100.0) * MASTER_DB_PER_STEP


def master_amp(percent):
    return 0.0 if percent <= 0 else db_to_amp(master_db(percent))


def soft_limit(x, knee=LIMIT_KNEE, ceiling=LIMIT_CEILING):
    """Keep |x| below `ceiling` without the harsh edge of a hard clip.

    Samples below `knee` pass through unchanged; above it they follow a tanh
    curve that meets the straight part smoothly and levels off at `ceiling`.
    It has no memory, so it adds no latency and cannot pump.
    """
    mag = np.abs(x)
    over = mag > knee
    if not over.any():
        return x
    span = ceiling - knee
    out = x.copy()
    out[over] = np.sign(x[over]) * (knee + span * np.tanh((mag[over] - knee) / span))
    return out
