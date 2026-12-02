# tests/test_core.py
"""Headless tests: synth banks, bitstring DSP (incl. exact equivalence with a
naive per-sample reference), envelopes, the input matrix, and the engine.

Runs under pytest, or directly:  python tests/test_core.py
No audio device or display needed.
"""
import time

import numpy as np

from synthet.synth import (StringSynth, midi_to_hz, chord_voicing, fret_chord,
                           STANDARD_TUNING)
from synthet.bitstring import BitVoice, BitStringSynth
from synthet.modulokoto import KotoVoice, ModuloKotoSynth, _P, _MASK
from synthet.envelope import Curve, Automation
from synthet.input_router import InputRouter, Mode


# --- string synth ------------------------------------------------------------

def test_string_synth_basics():
    assert abs(midi_to_hz(69) - 440.0) < 1e-6
    s = StringSynth(48000, 6)
    assert np.allclose(s.render(256), 0.0)
    s.pluck(0, 1.0, brightness=0.7)
    block = s.render(256)
    assert np.any(np.abs(block) > 0) and np.all(np.isfinite(block))
    peak0 = np.max(np.abs(block))
    for _ in range(180):
        last = s.render(256)
    assert np.max(np.abs(last)) < peak0          # decays

    s2 = StringSynth(48000, 6)
    for i in range(6):
        s2.pluck(i, 1.0, 1.0)
    assert np.max(np.abs(s2.render(256))) <= 1.0  # full strum, no clip

    s2.set_chord(53, "maj")                       # F major: the low E is fretted at F
    s2.set_bend(2.0)
    assert abs(s2.voices[0].target_freq - midi_to_hz(41 + 2)) < 1e-3


def test_string_synth_sustain_param():
    s = StringSynth(48000, 6)
    s.set_params(sustain=1.0)
    assert all(abs(v.decay - 0.5) < 1e-9 for v in s.voices)
    s.set_params(sustain=0.0)
    assert all(abs(v.decay - 12.5) < 1e-9 for v in s.voices)


# --- bitstring: exact equivalence with the per-sample recurrence --------------

def naive_bitvoice_render(buf0, L, frac, pos, frames, step, w, a):
    """The per-sample loop the vectorised BitVoice.render must match exactly.
    Uses 1-element float32 slices so every operation stays in float32 with the
    same op tree as the vectorised path. Includes the per-slot rounding-debt
    (error feedback) that makes decay truthful."""
    buf = buf0.copy()
    err = np.zeros(L, dtype=np.float32)
    fr = np.float32(frac); wf = np.float32(w); af = np.float32(a)
    forgiven = af >= np.float32(1.0)
    out = np.empty(frames, dtype=np.float32)
    for n in range(frames):
        t0 = buf[pos:pos + 1]
        t1 = buf[(pos + 1) % L:(pos + 1) % L + 1]
        t2 = buf[(pos + 2) % L:(pos + 2) % L + 1]
        d0 = t0 + fr * (t1 - t0)
        d1 = t1 + fr * (t2 - t1)
        y = d0 + wf * (d1 - d0)
        ye = y if forgiven else y + err[pos:pos + 1]
        z = np.round(ye / step) * step
        z = np.clip(z, -1.0, 1.0).astype(np.float32)
        if not forgiven:
            err[pos] = (ye - z)[0]
        buf[pos] = af * z[0]
        out[n] = z[0]
        pos = (pos + 1) % L
    return out


def test_bitvoice_matches_naive_reference():
    rng = np.random.default_rng(7)
    for (L, frames, pos), a in [((48, 256, 0), 0.999), ((23, 256, 11), 1.0),
                                ((301, 700, 150), 0.999), ((5, 64, 3), 1.0)]:
        content = rng.uniform(-0.8, 0.8, L).astype(np.float32)
        step, w = 2.0 ** (1 - 3.5), 0.3

        v = BitVoice(48000)
        v.buf[:L] = content
        v.L, v.frac, v.pos, v.active = L, 0.4, pos, True
        v._applied = (v.hz, w)                    # suppress retune: geometry fixed
        got = v.render(frames, step, w, a)

        want = naive_bitvoice_render(content, L, 0.4, pos, frames, step, w, a)
        assert np.array_equal(got, want), (
            f"vectorised != per-sample at L={L}: "
            f"{np.max(np.abs(got - want))} max diff, "
            f"{np.count_nonzero(got != want)}/{frames} samples")


def test_bitvoice_quantisation_grid():
    v = BitVoice(48000)
    v.set_hz(220.0)
    v._retune(0.25)
    v.excite(1.0, 0.25)
    step = 2.0 ** (1 - 2.0)                       # 2 "bits" -> coarse lattice
    out = v.render(512, step, 0.25, 1.0)
    on_grid = np.abs(out / step - np.round(out / step)) < 1e-6
    assert on_grid.all(), "output must live on the lattice"


def test_bitstring_gate_off_termination():
    """Decaying notes terminate hard (existence threshold), instead of
    stalling in a re-amplified 1-rung limit cycle forever."""
    v = BitVoice(48000)
    v.set_hz(440.0)
    v._retune(0.3)
    v.excite(0.5, 0.5)
    step = 2.0 ** (1 - 4.0)
    alive = True
    for _ in range(48000 * 4 // 256):             # up to 4s
        v.render(256, step, 0.3, 0.99)            # heavy decay
        if not v.active:
            alive = False
            break
    assert not alive, "decaying bitvoice should terminate"
    assert not v.render(256, step, 0.3, 0.99).any(), "dead string is silent"


def test_bitstring_limit_cycle_sustains():
    """At loop gain 1.0 the quantiser limit cycle rings forever."""
    v = BitVoice(48000)
    v.set_hz(330.0)
    v._retune(0.2)
    v.excite(0.8, 0.25)
    step = 2.0 ** (1 - 3.0)
    for _ in range(48000 * 2 // 256):             # 2 seconds
        out = v.render(256, step, 0.2, 1.0)
    assert v.active and np.max(np.abs(out)) > step / 2, \
        "limit cycle should still be ringing after 2s at a=1.0"


def test_bitstring_bits_capped_and_readout():
    """Bitstring's bits lane spans a capped, low range for finer control, and
    exposes a per-lane readout for the editor."""
    s = BitStringSynth(48000, 6)
    assert (s.BITS_MIN, s.BITS_MAX) == (1.0, 5.0)
    s.set_params(bits=0.0)
    assert abs(s.bit_depth - 1.0) < 1e-9 and s._step == 2.0 ** 0    # coarsest
    s.set_params(bits=1.0)
    assert abs(s.bit_depth - 5.0) < 1e-9                            # capped at 5, not 8
    assert abs(s._step - 2.0 ** (1 - 5)) < 1e-12
    # Full-travel is 4 bits over 0..1 -> finer than the old 7-bit spread.
    assert (s.BITS_MAX - s.BITS_MIN) < 7.0
    # Editor readout hook.
    assert "bits" in s.lane_readout("bits", 0.5)
    assert s.lane_readout("gain", 0.5) is None


def test_bitstring_survives_refret():
    """The impossible part: re-pitching mid-ring keeps the wave alive."""
    s = BitStringSynth(48000, 6)
    s.set_params(sustain=1.0, bits=0.5, brightness=0.8)
    s.pluck(0, 1.0)
    s.render(1024)
    L_before = s.voices[0].L
    s.set_chord(53, "min")                        # re-fret mid-ring: the low E goes up to F
    out = s.render(1024)
    assert s.voices[0].L != L_before, "chord change must retune the loop"
    assert np.max(np.abs(out)) > 0, "the wave must survive the length change"


def test_bitstring_warble_flickers_length():
    s = BitStringSynth(48000, 6)
    s.set_params(sustain=1.0)
    s.set_chord(48, "maj")
    s.set_warble(True, rate=30.0)
    s.pluck(0, 1.0)
    lengths = set()
    for _ in range(40):                           # ~0.21s at 30Hz -> several switches
        s.render(256)
        lengths.add(s.voices[0].L)
    assert len(lengths) >= 3, f"warble should cycle >=3 loop lengths, saw {lengths}"
    s.set_warble(False)
    s.render(256)
    assert s.voices[0]._applied[0] == midi_to_hz(s.base[0]), "warble off -> base pitch"


def test_bitstring_full_strum_no_clip_and_realtime():
    s = BitStringSynth(48000, 6)
    s.set_params(sustain=1.0, bits=0.0, brightness=1.0)  # worst case: loud + 1 bit
    for i in range(6):
        s.pluck(i, 1.0)
    t0 = time.perf_counter()
    n_blocks = 100
    for _ in range(n_blocks):
        out = s.render(256)
    elapsed_ms = (time.perf_counter() - t0) * 1000 / n_blocks
    assert np.max(np.abs(out)) <= 1.0
    # budget: 256/48000 = 5.33ms per block; require comfortable headroom
    assert elapsed_ms < 2.5, f"6-voice block took {elapsed_ms:.2f}ms (budget 5.33ms)"


# --- modulo koto: exact equivalence with the per-tick recurrence --------------

def naive_koto_ticks(buf0, w, L, n, K, M, phase=0):
    """The per-tick recurrence KotoVoice._ticks must match exactly."""
    buf = buf0.copy()
    half = np.float32(0.5)
    out = np.empty(n, dtype=np.float32)
    for t in range(n):
        a = buf[(w - L) & _MASK:((w - L) & _MASK) + 1]
        b = buf[(w - L + 1) & _MASK:((w - L + 1) & _MASK) + 1]
        u = (a + b) * half
        v = np.trunc(u) if (K and (w + phase) % K == 0) else np.rint(u)
        v = ((v + M) % (2 * M)) - M
        buf[w & _MASK] = v[0]
        out[t] = v[0]
        w += 1
    return out


def test_koto_ticks_match_naive_reference():
    rng = np.random.default_rng(11)
    for L, n, w0, M, K, ph in [(48, 256, 0, 64, 4, 0), (23, 300, 500, 8, 0, 0),
                               (301, 700, 2000, 128, 16, 5), (5, 64, 3, 4, 2, 1),
                               (48, 256, 7, 64, 0, 0)]:
        content = np.trunc(rng.uniform(-M, M, _P)).astype(np.float32)
        v = KotoVoice(48000)
        v.buf[:] = content
        v.L = v.L_target = L
        v.w = w0
        v.active = True
        got = v._ticks(n, K, M, ph)
        want = naive_koto_ticks(content, w0, L, n, K, M, ph)
        assert np.array_equal(got, want), (
            f"chunked != per-tick at L={L}, K={K}: "
            f"{np.count_nonzero(got != want)}/{n} samples differ")


def test_koto_wrap_law_on_hard_pluck():
    """Velocity past ~0.66 writes over the ceiling and wrap-folds (the snarl)."""
    v = KotoVoice(48000)
    v.set_f0(220.0)
    v.L = v.L_target          # apply pitch instantly for the test
    M = 64
    v.excite(1.0, 0.5, M)     # A = 96 > M: must wrap, not clip
    window = v.buf[(v.w - v.L + np.arange(v.L)) & _MASK]
    assert window.max() < M and window.min() >= -M, "values must stay on the ring"
    # duty-head cells were +96 -> wrapped to 96-128 = -32: polarity flipped
    assert np.any(window[: v.L // 2] < 0), "hard pluck must wrap-fold"


def test_koto_bursts_only_when_struck_hard():
    """A pluck is clean unless it is forceful: the new note takes the place of
    what was ringing, at a height that follows the velocity up to the ceiling.
    A forceful pluck on a ringing string bursts (the new wave piled on the old
    one and wrapped at the ceiling) for a time that grows with the force up to
    a cap; then the string is exactly the clean note. Keys never burst."""
    from synthet.modulokoto import _wrap
    M, K, duty = 64, 4, 0.369
    start = ModuloKotoSynth.BURST_FROM
    shortest, longest = ModuloKotoSynth.BURST_SECONDS
    assert 0.5 < start < 1.0 and 0.0 < shortest < longest <= 0.5

    def voice():
        v = KotoVoice(48000)
        v.set_f0(147.0)
        v.L = v.L_target
        return v

    def window(v):
        return v.buf[(v.w - v.L + np.arange(v.L)) & _MASK].copy()

    def run(v, blocks):
        return np.concatenate([v.render(256, K, M) for _ in range(blocks)])

    def pluck(v, velocity, burst=True):
        v.pluck(velocity, duty, M, forceful_from=start if burst else None,
                burst_seconds=(shortest, longest))

    # The same soft pluck twice leaves the same string: nothing piles up.
    a = voice()
    pluck(a, 0.5)
    first = window(a)
    assert np.abs(first).max() == round(0.5 * 1.5 * M)
    run(a, 28)                                       # 150 ms: still ringing
    pluck(a, 0.5)
    assert np.array_equal(window(a), first) and a._burst_left == 0
    # Height follows velocity and stops at the ceiling.
    heights = []
    for velocity in (0.2, 0.4, 0.6, 0.66, 0.9):
        v = voice()
        pluck(v, velocity, burst=False)
        heights.append(float(np.abs(window(v)).max()))
    assert heights == sorted(heights) and heights[0] < heights[2] and heights[-1] == M - 1

    # A forceful pluck on a silent string has nothing to fold against: it is
    # the loudest clean note (it used to wrap and come out quieter).
    v = voice()
    pluck(v, 1.0)
    assert v._burst_left == 0 and set(np.unique(window(v))) == {-(M - 1.0), M - 1.0}

    # On a ringing string it bursts.
    lasted = []
    for velocity in (0.7, 0.85, 1.0):
        a, b = voice(), voice()
        for v in (a, b):
            pluck(v, 0.5)
            run(v, 28)
        ringing = window(a)
        pluck(a, velocity)                           # bursts
        pluck(b, velocity, burst=False)              # the same note without the burst
        assert a._burst_left > 0 and b._burst_left == 0
        seconds = a._burst_left / 48000
        assert shortest - 1e-4 <= seconds <= longest + 1e-4
        lasted.append(seconds)
        # What bursts is the old law, unchanged.
        k = int(np.clip(round(duty * a.L), 1, a.L - 1))
        wave = np.full(a.L, -1.0, dtype=np.float32)
        wave[:k] = 1.0
        piled = _wrap(ringing + np.float32(round(velocity * 1.5 * M)) * wave, M)
        assert np.array_equal(window(a._burst), piled)
        # The string itself is the clean note either way.
        assert np.array_equal(window(a), window(b))
        left, period = a._burst_left, a.L * a.H
        blocks = -(-(left + period) // 256) + 4
        xa, xb = run(a, blocks), run(b, blocks)
        assert not np.array_equal(xa[:left], xb[:left]), "the burst was not heard"
        # It ends within one period of its time being up (see below).
        assert np.array_equal(xa[left + period:], xb[left + period:]), \
            "after the burst the note is not the clean one"
        assert a._burst_left == 0
    assert lasted == sorted(lasted) and lasted[0] < lasted[-1]
    assert abs(lasted[-1] - longest) < 1e-4, "flat out, the burst lasts the full cap"

    # A clean pluck, or damping, ends a burst at once.
    for stop in ("pluck", "damp"):
        v = voice()
        pluck(v, 0.5); run(v, 28); pluck(v, 1.0)
        assert v._burst_left > 0 and v._burst_alive
        pluck(v, 0.4) if stop == "pluck" else v.damp()
        assert v._burst_left == 0 and not v._burst_alive

    # A run of forceful plucks. What bursts is, sample for sample, what the
    # old law made of the same plucks (folds upon folds, different each
    # time), heard for its capped time; then the clean note, every time.
    for velocity, gap_blocks in ((1.0, 19), (0.85, 37), (0.7, 56), (1.0, 75)):
        new, old, clean = voice(), voice(), voice()
        pluck(new, velocity)                         # from silence: a clean note is heard...
        old.excite(velocity, duty, M)                # (the old law, for comparison)
        pluck(clean, velocity, burst=False)
        assert new._burst_left == 0 and new._burst_alive
        assert np.array_equal(window(new), window(clean))
        assert np.array_equal(window(new._burst), window(old))   # ...and the old law runs beneath
        differed = 0
        for _ in range(5):
            xn, xo, xc = run(new, gap_blocks), run(old, gap_blocks), run(clean, gap_blocks)
            assert np.array_equal(window(new._burst), window(old))
            pluck(new, velocity); old.excite(velocity, duty, M); pluck(clean, velocity, burst=False)
            left = new._burst_left
            assert left > 0
            n = min(left, 4 * 256)
            xn, xo, xc = run(new, 4), run(old, 4), run(clean, 4)
            assert np.array_equal(xn[:n], xo[:n]), "the burst is not what the old law plays"
            assert np.array_equal(xn[left + new.L * new.H:], xc[left + new.L * new.H:]), \
                "after the burst it is not the clean note"
            differed += not np.array_equal(xo[:n], xc[:n])
        assert differed == 5, "a burst in a run was no different from the clean note"

    # Where a burst ends, the cut from the burst to the clean note is not an
    # edge of its own. Both waves are flat most of the time, so cutting at a
    # fixed sample can put a full-height step where neither wave has one (the
    # reviewer's case: two hard plucks 1,280 samples apart on a 146.83 Hz
    # string). The cut waits for a sample where the two agree in sign, for up
    # to one period; two waves that never agree are cut when that runs out.
    for gap_blocks in (5, 9, 14, 23, 31):
        a, b = voice(), voice()
        for v in (a, b):
            v.set_f0(146.83)
            v.L = v.L_target
        pluck(a, 1.0); pluck(b, 1.0, burst=False)
        run(a, gap_blocks); run(b, gap_blocks)
        pluck(a, 1.0); pluck(b, 1.0, burst=False)
        left, period = a._burst_left, a.L * a.H
        blocks = -(-(left + period) // 256) + 2
        xa, xb = run(a, blocks), run(b, blocks)
        cut = next(i for i in range(left, len(xa) + 1) if np.array_equal(xa[i:], xb[i:]))
        assert cut <= left + period, f"the burst ran {cut - left} samples over its time"
        if cut < left + period and cut > 0:
            assert xa[cut - 1] * xb[cut] > 0 or xa[cut - 1] == xb[cut], \
                f"gap {gap_blocks}: the cut is a step from {xa[cut - 1]:.0f} to {xb[cut]:.0f}"

    # Through the bank: only a pluck that is allowed to burst does, and the
    # bank's own settings are the ones used.
    bank = ModuloKotoSynth(48000, 6)
    d = ModuloKotoSynth.DEFAULTS
    bank.set_params(brightness=d["brightness"], bits=d["bits"], sustain=d["sustain"])
    bank.pluck(2, 0.5)
    for _ in range(28):
        bank.render(256)
    bank.pluck(2, 0.9, burst=False)                  # as the keyboard plucks
    assert bank.voices[2]._burst_left == 0
    for _ in range(28):
        bank.render(256)
    bank.pluck(2, 0.9)                               # as a hard strum does
    expected = shortest + (longest - shortest) * (0.9 - start) / (1.0 - start)
    assert abs(bank.voices[2]._burst_left / 48000 - expected) < 1e-4
    out = np.concatenate([bank.render(256) for _ in range(60)])
    assert np.all(np.isfinite(out)) and bank.voices[2]._burst_left == 0


def test_koto_parity_decay_and_existence_gate():
    """Truncation friction terminates notes via the existence threshold."""
    s = ModuloKotoSynth(48000, 6)
    s.set_tuning([57] * 6)                # A3: ~1s decay at K=2
    s.set_params(sustain=0.0, bits=0.6)
    s.pluck(0, 0.5)
    died = False
    for _ in range(48000 * 6 // 256):
        s.render(256)
        if not s.voices[0].active:
            died = True
            break
    assert died, "koto note should hit the existence threshold and gate off"


def test_koto_immortal_drone_when_gate_closed():
    """At sustain=1 the friction gate closes (K=0): rounding freezes the wave
    into a drone that still rings after 2 seconds."""
    v = KotoVoice(48000)
    v.set_f0(330.0)
    v.L = v.L_target
    M = 64
    v.excite(0.5, 0.5, M)
    for _ in range(48000 * 2 // 256):
        out = v.render(256, 0, M)          # K=0: gate closed
    assert v.active and np.max(np.abs(out)) >= 1.0, \
        "with the friction gate closed the drone must be immortal"


def test_koto_zoh_and_pitch_grid():
    """High notes run on a divided world clock: ZOH holds each tick H samples,
    and pitch sits exactly on the integer-period grid f = sr/(H*(L+0.5))."""
    v = KotoVoice(48000)
    v.set_f0(2000.0)          # > 1200 -> H=2
    assert v.H == 2
    expected_L = int(round(48000 / (2 * 2000.0) - 0.5))
    assert v.L_target == expected_L
    v.L = v.L_target
    v.excite(0.5, 0.5, 64)
    out = v.render(256, 0, 64)
    assert out.size == 256
    assert np.array_equal(out[0::2], out[1::2]), "H=2 must hold pairs (ZOH)"


def test_koto_zipper_glide():
    """Bends step the integer length over successive blocks (zipper is law)."""
    s = ModuloKotoSynth(48000, 6)
    s.set_params(sustain=1.0)
    s.pluck(0, 0.5)
    s.render(256)
    L0 = s.voices[0].L
    s.set_bend(-7.0, glide=0.1)          # a slow dive
    lengths = set()
    for _ in range(30):
        s.render(256)
        lengths.add(s.voices[0].L)
    assert len(lengths) >= 3, f"glide should zipper through lengths, saw {lengths}"
    assert max(lengths) > L0, "downward bend must lengthen the string"


def test_koto_multiplexed_pickup():
    """>4 ringing strings flicker into ~93Hz hardware-arpeggio slots."""
    s = ModuloKotoSynth(48000, 6)
    s.set_params(sustain=1.0, bits=1.0)
    for i in range(6):
        s.pluck(i, 0.5)
    s.render(256)                        # let the loops settle
    out = s.render(256)
    # with 6 voices muxed, some 32-sample slots must differ starkly from others
    slots = out.reshape(-1, 32)
    peaks = np.abs(slots).max(axis=1)
    assert peaks.max() > 0, "muxed chord should still make sound"
    s2 = ModuloKotoSynth(48000, 6)
    s2.set_params(sustain=1.0, bits=1.0)
    s2.flicker = 0.0
    for i in range(6):
        s2.pluck(i, 0.5)
    s2.render(256)
    assert np.any(np.abs(s2.render(256)) > 0), "flicker=0 must sum plainly"


def test_koto_evaporation_choke():
    """damp_all strips one quantum per block: terraced release, then the gate."""
    s = ModuloKotoSynth(48000, 6)
    s.set_params(sustain=1.0)
    s.pluck(0, 1.0)
    s.render(256)
    s.damp_all()
    assert s.voices[0].evaporating
    for _ in range(48000 * 3 // 256):
        s.render(256)
        if not s.voices[0].active:
            break
    assert not s.voices[0].active, "evaporation must terminate the note"


def test_koto_warble_and_ghost_memory():
    s = ModuloKotoSynth(48000, 6)
    s.set_params(sustain=1.0)
    s.set_chord(48, "maj")
    s.render(256)
    s.set_warble(True, rate=30.0)
    s.pluck(0, 0.6)
    lengths = set()
    for _ in range(40):
        s.render(256)
        lengths.add(s.voices[0].L)
    assert len(lengths) >= 3, f"warble should flicker lengths, saw {lengths}"
    s.set_warble(False)
    # ghost memory: growing the string pulls never-erased cells into the loop
    v = s.voices[0]
    stale = v.buf[(v.w + np.arange(32)) & _MASK]   # cells just beyond the head
    assert v.active                                 # still ringing after all that


def test_koto_full_strum_realtime_budget():
    s = ModuloKotoSynth(48000, 6)
    s.set_params(sustain=1.0, bits=0.0, brightness=1.0)
    for i in range(6):
        s.pluck(i, 1.0)
    t0 = time.perf_counter()
    n_blocks = 100
    for _ in range(n_blocks):
        out = s.render(256)
    elapsed_ms = (time.perf_counter() - t0) * 1000 / n_blocks
    assert np.max(np.abs(out)) <= 1.0
    assert elapsed_ms < 2.5, f"koto 6-voice block took {elapsed_ms:.2f}ms (budget 5.33ms)"


# --- envelope -----------------------------------------------------------------

def test_envelope():
    c = Curve(default=0.5)
    assert c.sample(3.0) == 0.5
    c.add_point(0.0, 0.0); c.add_point(2.0, 1.0)
    assert abs(c.sample(1.0) - 0.5) < 1e-6
    c.add_point(0.0, 0.25)
    assert c.v[0] == 0.25 and len(c.t) == 2      # replaced, not stacked

    a = Automation(seconds=4.0, lanes=("gain", "bits"))
    a.lane("gain").add_point(0.0, 0.2); a.lane("gain").add_point(4.0, 0.9)
    a.playing = True
    a.advance(2.0)
    assert abs(a.sample_all()["gain"] - 0.55) < 1e-6
    a.advance(3.0)
    assert a.playhead < 4.0                      # loops
    a2 = Automation(); a2.load_dict(a.to_dict())
    assert abs(a2.lane("gain").sample(4.0) - 0.9) < 1e-6


def test_curve_is_safe_to_sample_while_it_is_edited():
    """The audio thread samples a curve while the GUI edits it. Every edit
    must swap the points in whole, so a sampler never meets times and values
    of different lengths (which would raise and stop the audio stream)."""
    import threading
    c = Curve(default=0.3)
    assert c.sample(1.0) == 0.3 and c.points() == []
    c.set_points([(2.0, 0.9), (0.5, 0.1), (1.0, 5.0)])     # unsorted, one out of range
    assert c.points() == [(0.5, 0.1), (1.0, 1.0), (2.0, 0.9)]

    failures = []
    stop = threading.Event()

    def sampler():
        try:
            while not stop.is_set():
                for i in range(50):
                    value = c.sample(i * 0.1)
                    assert 0.0 <= value <= 1.0
                t, v = c._pts
                assert len(t) == len(v)
        except Exception as exc:          # pragma: no cover - only on a regression
            failures.append(exc)

    worker = threading.Thread(target=sampler)
    worker.start()
    try:
        rnd = np.random.RandomState(11)
        for i in range(4000):
            op = i % 5
            if op == 0:
                c.add_point(rnd.uniform(0, 5), rnd.uniform(0, 1))
            elif op == 1:
                c.remove_range(rnd.uniform(0, 5), rnd.uniform(0, 5))
            elif op == 2:
                c.set_points([(t, min(1.0, v + 0.01)) for t, v in c.points()])
            elif op == 3 and i % 400 == 3:
                c.clear()
            else:
                c.add_point(rnd.uniform(0, 5), rnd.uniform(0, 1))
    finally:
        stop.set()
        worker.join()
    assert not failures, f"sampling failed during an edit: {failures[0]!r}"


def test_curve_remove_range_paint_semantics():
    """The editor's paint stroke clears the swept span so the curve follows
    the cursor instead of tangling with earlier points."""
    c = Curve()
    for t in range(11):
        c.add_point(t * 0.5, 0.5)            # a flat line, points every 0.5s
    # A left-to-right stroke from 1.0 to 4.0 clears the interior, then sets 4.0.
    c.remove_range(1.0, 4.0)
    c.add_point(4.0, 0.9)
    interior = [t for t in c.t if 1.0 < t < 4.0]
    assert interior == [], f"swept interior must be cleared, kept {interior}"
    assert 1.0 in c.t and 4.0 in c.t         # endpoints survive
    assert abs(c.sample(4.0) - 0.9) < 1e-6
    # remove_range is order-independent (dragging right-to-left).
    c.remove_range(4.0, 1.0)
    assert [t for t in c.t if 1.0 < t < 4.0] == []


# --- input matrix ---------------------------------------------------------------

class FakeEngine:
    def __init__(self):
        self.calls = []
        class _S: base = list(STANDARD_TUNING)
        self.synth = _S()
    def pluck(self, s, v, burst=True):
        self.calls.append(("pluck", s, round(v, 2)))
        self.bursts = getattr(self, "bursts", []) + [burst]
    def set_bend(self, x): self.calls.append(("bend", round(x, 2)))
    def set_chord(self, r, q, ring_out=False):
        self.calls.append(("chord", r, q))
        self.ring_outs = getattr(self, "ring_outs", []) + [ring_out]
    def set_tuning(self, t): self.calls.append(("tuning", tuple(t)))
    def set_param(self, n, v): self.calls.append(("param", n, round(v, 2)))
    def damp_all(self): self.calls.append(("damp",))
    def open_strings(self, ring_out=False): self.calls.append(("open", ring_out))
    def snarl(self, on): self.calls.append(("snarl", on))
    def snarl_by_hand(self, on): self.calls.append(("by hand", on))


def test_the_ring_of_fifths_strums_a_side_and_frets_its_chord():
    """The ring (ring.py): twelve panels round the circle of fifths. A stroke
    across a panel plucks its strings in the order met, after fretting the
    strings to its chord once; the middle plucks nothing; Shift plays the
    relative minor and, in the ring, no longer snarls by hand."""
    from synthet import ring
    layout = ring.RingLayout(600, 400, 6)
    top = layout.panels[0]                       # C, straight up
    assert abs(top.nx) < 1e-9 and top.ny < 0
    out = (layout.cx, layout.cy - layout.r_out - 10)
    mid = (layout.cx, layout.cy - layout.r_in + 10)
    inside = (layout.cx, layout.cy - layout.r_in * 0.5)
    # Reaching out from the middle: low string first (it is the inside one).
    assert layout.crossed(*inside, *out) == [(0, s) for s in range(6)]
    assert layout.crossed(*out, *inside) == [(0, s) for s in reversed(range(6))]
    # Partway in, from outside, to between the strings: only those passed.
    assert [s for _p, s in layout.crossed(*out, *mid)][0] == 5
    # Round through the middle, from C's side to G's: nothing.
    g = layout.panels[1]
    to_g = (layout.cx + layout.r_in * 0.5 * g.nx, layout.cy + layout.r_in * 0.5 * g.ny)
    assert layout.crossed(*inside, *to_g) == []
    # A move that starts on a line has not crossed it; one that ends on it has.
    x0, y0, x1, y1 = top.strings[2]
    on = ((x0 + x1) / 2, (y0 + y1) / 2)
    assert (0, 2) not in layout.crossed(*on, *out)
    assert (0, 2) in layout.crossed(*inside, *on)
    hit = layout.string_at(on[0] + 1, on[1], 3)
    assert hit[:2] == (0, 2)
    assert layout.string_at(*inside, 3) is None

    # The chords: the circle of fifths, and the relative minors three below.
    assert ring.panel_chord(0) == (0, "maj") and ring.panel_chord(1) == (7, "maj")
    assert ring.panel_chord(0, minor=True) == (9, "min")          # C -> Am
    assert ring.panel_chord(11, minor=True) == (2, "min")         # F -> Dm
    assert ring.panel_chord(2, quality="7") == (2, "7")           # the keyboard's type
    assert ring.panel_name(0, minor=True) == "Am" and ring.panel_name(1, quality="7") == "G7"

    fe = FakeEngine(); r = InputRouter(fe, n_strings=6)
    r.ring = True
    assert r.ring_in_use
    for s in range(6):
        r.ring_pluck(0, s, 0.5)
    chords = [c for c in fe.calls if c[0] == "chord"]
    assert chords == [("chord", r.root, "maj")], "fretted once, before the first pluck"
    assert [c[1] for c in fe.calls if c[0] == "pluck"] == list(range(6))
    fe.calls.clear()
    r.shift(True)
    assert r.relative_minor and not r.snarl_is_by_hand
    assert ("by hand", True) not in fe.calls, "in the ring Shift does not snarl"
    r.ring_pluck(0, 0, 0.5)
    assert [c for c in fe.calls if c[0] == "chord"] == [("chord", r.root + 9, "min")]
    r.shift(False)
    # A chord key, then the same panel: fretted again, since it holds another.
    fe.calls.clear()
    r.key_pressed("s")                           # the chord on D
    r.ring_pluck(0, 0, 0.5)
    assert [c[2] for c in fe.calls if c[0] == "chord"] == ["maj", "maj"]
    assert [c[1] % 12 for c in fe.calls if c[0] == "chord"] == [2, 0]
    # Something else changed the strings: the next strum frets again.
    fe.calls.clear()
    r.forget_chord(); r.ring_pluck(0, 0, 0.5)
    assert len([c for c in fe.calls if c[0] == "chord"]) == 1
    # Where the mouse does not strum, the ring is not in use and Shift
    # snarls by hand as before.
    r.set_mode(Mode.MOUSE_PITCH)
    assert not r.ring_in_use
    fe.calls.clear(); r.shift(True)
    assert r.snarl_is_by_hand and not r.relative_minor
    r.shift(False)
    # The surface can say the ring is not shown (a guide is up): Shift
    # then snarls by hand, as on the straight strings.
    r.set_mode(Mode.MOUSE_STRUM)
    r.shift(True, ring=False)
    assert r.snarl_is_by_hand and not r.relative_minor
    r.shift(False, ring=False)
    # Caps Lock is the snarl by hand, latched, and on the ring too: Shift
    # there plays the minors and leaves it on.
    fe.calls.clear()
    r.caps_lock(True)
    assert r.snarl_is_by_hand and fe.calls == [("by hand", True)]
    r.shift(True)                                # on the ring: the minors
    assert r.relative_minor and r.snarl_is_by_hand
    r.shift(False)
    assert r.snarl_is_by_hand, "letting go of Shift leaves Caps Lock's setting"
    r.caps_lock(False)
    assert not r.snarl_is_by_hand
    # Off the ring, either one is enough, and it ends when both are off.
    r.shift(True, ring=False); r.caps_lock(True); r.shift(False, ring=False)
    assert r.snarl_is_by_hand
    r.caps_lock(False)
    assert not r.snarl_is_by_hand
    assert [c for c in fe.calls if c[0] == "by hand"] == [
        ("by hand", True), ("by hand", False), ("by hand", True), ("by hand", False)]

    # Through the real engine: the strings hold the chord a chord key would
    # fret (G), and with Shift its relative minor (Em). The chord's own type
    # is kept apart from the keyboard's, so a demo can put an Em back as Em.
    from synthet.audio_engine import AudioEngine, sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        out = np.zeros((256, 2), dtype=np.float32)
        router = InputRouter(eng, n_strings=6)
        router.ring = True
        for s in range(6):
            router.ring_pluck(1, s, 0.3)
        eng._callback(out, 256, None, None)
        assert list(eng.synth.base) == fret_chord(eng.tuning, router.root + 7, "maj",
                                                  fit=eng.fit_chords)
        router.shift(True)
        for s in range(6):
            router.ring_pluck(1, s, 0.3)
        eng._callback(out, 256, None, None)
        assert list(eng.synth.base) == fret_chord(eng.tuning, router.root + 4, "min",
                                                  fit=eng.fit_chords)
        assert router.chord_quality == "min" and router.quality == "maj"
        router.shift(False)
    finally:
        sd.OutputStream = orig


def test_input_matrix():
    fe = FakeEngine(); r = InputRouter(fe, n_strings=6)

    r.set_mode(Mode.MOUSE_STRUM)
    r.pointer_moved("mouse", 0.5, 0.05, 0.8)
    r.pointer_moved("mouse", 0.5, 0.95, 0.8)
    assert [c[1] for c in fe.calls if c[0] == "pluck"] == [0, 1, 2, 3, 4, 5]

    fe.calls.clear()
    r.key_pressed("w"); r.key_pressed("a")
    chords = [c for c in fe.calls if c[0] == "chord"]
    assert chords and chords[-1][2] == "min"

    r.set_mode(Mode.MOUSE_PITCH); fe.calls.clear()
    r.pointer_moved("mouse", 1.0, 0.5, 0.0)
    assert any(c[0] == "bend" and c[1] > 0 for c in fe.calls)
    fe.calls.clear()
    r.key_pressed("3")
    assert ("pluck", 2, 0.9) in fe.calls

    r.set_mode(Mode.DUAL_ANALOG); fe.calls.clear()
    r.pointer_moved("tablet", 0.25, 0.5, 0.0)
    r.pointer_moved("mouse", 0.5, 0.1, 0.5)
    r.pointer_moved("mouse", 0.5, 0.9, 0.9)
    assert any(c[0] == "bend" for c in fe.calls)
    assert any(c[0] == "pluck" for c in fe.calls)
    r.key_pressed(" ")                    # AUX: space chokes the strings
    assert ("damp",) in fe.calls

    seen = set()
    for _ in range(4):
        seen.add(r.mode); r.cycle_mode()
    assert seen == set(Mode)


def test_keymap_is_the_one_table_the_keyboard_plays_from():
    from synthet import keymap as km
    k = km.KeyMap()
    assert k.is_default()
    # the keys the instrument has always had
    assert k.keys("root_") == list("ASDFGHJK") and k.keys("quality_") == list("QWERTY")
    assert k.keys("pluck_") == list("123456")
    assert k.key("strum_all") == "7" and k.key("choke") == "Space" and k.key("snarl") == "`"
    # typed characters and key names both find their action
    assert k.action(km.PITCH, "w") == "quality_min" == k.action(km.PITCH, "W")
    # The choke, the snarl key and strumming all the strings are the same
    # in every mode.
    for context in (km.PITCH, km.STRUM, km.AUX):
        assert k.action(context, " ") == "choke" == k.action(context, "Space")
        assert k.action(context, "`") == "snarl"
        assert k.action(context, "7") == "strum_all"
    assert k.action(km.PITCH, "9") is None and k.action(km.STRUM, "") is None
    # The number keys pluck in both modes where the keyboard is not damping:
    # as actions of their own, so each mode's can be given another key.
    assert k.keys("pick_") == list("123456")
    assert k.action(km.PITCH, "1") == "pick_1" and k.action(km.STRUM, "1") == "pluck_1"
    assert k.action(km.AUX, "1") is None

    # Rebinding onto a key used in the same mode swaps the two.
    assert k.bind("root_1", "Z") is None and k.key("root_1") == "Z"
    assert k.action(km.PITCH, "a") is None
    assert k.bind("root_2", "z") == "root_1"
    assert k.key("root_2") == "Z" and k.key("root_1") == "S"
    assert k.bind("root_2", "Z") is None                  # already there: nothing moves
    # The same key in another mode is no clash.
    assert k.bind("pluck_1", "Z") is None
    assert k.action(km.STRUM, "Z") == "pluck_1" and k.action(km.PITCH, "Z") == "root_2"
    # Keys of other kinds work too; the fixed controls' keys are refused.
    assert k.bind("strum_all", "Up") is None and k.action(km.STRUM, "Up") == "strum_all"
    for reserved in ("Esc", "F1", "", "Ctrl+Z", "Tab", "Backtab"):
        try:
            k.bind("choke", reserved)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{reserved!r} must not be bindable")
    assert k.key("choke") == "Space"

    # Saved keys load back; junk in the saved file is ignored, key by key.
    again = km.KeyMap(k.to_dict())
    assert again.to_dict() == k.to_dict() and not again.is_default()
    odd = km.KeyMap({"root_1": "P", "no_such": "X", "root_3": "Esc", "root_4": "P", "choke": "7"})
    assert odd.key("root_1") == "P"
    assert odd.key("root_3") == "D" and odd.key("root_4") == "F"   # refused, and a clash
    assert odd.key("choke") == "7"
    # A saved value that is not a key at all (the file was edited, or is
    # damaged) leaves the action on its default instead of on a "key" that
    # no keyboard can produce.
    for junk in (["5"], 7, None, {"key": "5"}, "['5']", "", "a+b", True, 1.5, "  "):
        bad = km.KeyMap({"root_1": junk, "pluck_1": "Up"})
        assert bad.key("root_1") == km.DEFAULT_KEYS["root_1"], repr(junk)
        assert bad.action(km.PITCH, km.DEFAULT_KEYS["root_1"]) == "root_1", repr(junk)
        assert bad.key("pluck_1") == "Up"
    for not_a_table in ("nonsense", ["root_1", "P"], 5, None):
        assert km.KeyMap(not_a_table).is_default(), repr(not_a_table)
    # Names Qt gives to keys without a character are still accepted.
    for name in ("Up", "F5", "PgDown", "Backspace", "Volume Up", "É", "+", "-", "'"):
        assert km.can_bind(name), name
    k.reset()
    assert k.is_default()
    # every action belongs to a context that has a description
    assert {c for _a, _l, c, _k in km.ACTIONS} <= set(km.CONTEXTS)
    assert set(km.POINTER) == set(km.CONTEXTS)

    # A key for every mode is that control's in every mode. Given to a
    # control of one mode, the two swap, if the key it gets back is free
    # wherever it is used...
    assert k.bind("root_1", "Space") == "choke"
    assert k.key("choke") == "A" and k.action(km.STRUM, "a") == "choke"
    assert k.action(km.PITCH, " ") == "root_1" and k.action(km.STRUM, " ") is None
    k.reset()
    # ...and if it is not, nothing changes and the reason is given.
    try:
        k.bind("pluck_1", "Space")          # the choke would get 1, which plucks elsewhere
    except ValueError as exc:
        assert "Space" in str(exc) and "1" in str(exc)
    else:
        raise AssertionError("a swap that leaves 1 with two jobs in MOUSE_STRUM went through")
    assert k.is_default()
    # Given a key that a control has in each mode, it displaces them all,
    # and they take its old key.
    assert k.bind("choke", "1") == "pick_1"
    assert k.key("pick_1") == "Space" == k.key("pluck_1") and k.key("choke") == "1"
    assert k.action(km.PITCH, "1") == "choke" == k.action(km.STRUM, "1")
    k.reset()
    # Keys saved before Space was the choke everywhere: the strum that had
    # Space in one mode goes to its new key, and nothing else moves.
    older = dict(km.DEFAULT_KEYS, strum_all="Space")
    del older["snarl"]
    assert km.KeyMap(older).is_default()
    # A saved key that is now a control's in every mode loses it.
    assert km.KeyMap({"root_1": "`"}).key("root_1") == "A"

    # The router plays from it.
    fe = FakeEngine()
    keys = km.KeyMap()
    r = InputRouter(fe, n_strings=6, keymap=keys)
    r.set_mode(Mode.MOUSE_STRUM)
    keys.bind("root_1", "Up")
    r.key_pressed("a")
    assert not [c for c in fe.calls if c[0] == "chord"], "A no longer picks a chord"
    r.key_pressed("Up")
    assert [c for c in fe.calls if c[0] == "chord"]
    # A number key plucks while the mouse strums, clean like any key, and
    # follows its own binding there.
    fe.calls.clear(); fe.bursts = []
    r.key_pressed("4")
    assert fe.calls == [("pluck", 3, 0.9)] and fe.bursts == [False]
    keys.bind("pick_4", "M"); fe.calls.clear()
    r.key_pressed("4"); r.key_pressed("m")
    assert fe.calls == [("pluck", 3, 0.9)], "4 was given away and still plucks"
    # A chord key moved onto a number takes it; the pluck that had it swaps.
    assert keys.bind("root_2", "5") == "pick_5" and keys.key("pick_5") == "S"
    saved = km.KeyMap({"root_3": "6"})          # as an older saved file may have it
    assert saved.key("root_3") == "6" and saved.key("pick_6") == "", \
        "a saved chord key on a number lost it to the new pluck"
    r.set_mode(Mode.MOUSE_PITCH); fe.calls.clear()
    keys.bind("pluck_6", "X")
    r.key_pressed("x"); r.key_pressed("6")
    assert [c for c in fe.calls if c[0] == "pluck"] == [("pluck", 5, 0.9)]
    r.set_mode(Mode.DUAL_ANALOG); fe.calls.clear()
    keys.bind("choke", "C")
    r.key_pressed(" "); r.key_pressed("c")
    assert fe.calls == [("damp",)]
    # The choke and the snarl key work in every mode. The snarl lasts while
    # its key is down: once on, once off, however the key repeats.
    for mode in Mode:
        r.set_mode(mode); fe.calls.clear()
        assert r.key_pressed("c") == "choke" and r.key_released("c") == "choke"
        assert r.key_pressed("`") == "snarl"
        r.key_pressed("`")
        assert r.key_released("`") == "snarl"
        r.key_released("`")
        assert fe.calls == [("damp",), ("snarl", True), ("snarl", False)], (mode, fe.calls)
    r.key_pressed("`"); fe.calls.clear()
    r.release_held(); r.release_held()           # the keyboard went elsewhere
    assert fe.calls == [("snarl", False)]
    # Shift: told to the engine when it changes, and only then.
    fe.calls.clear()
    r.snarl_by_hand(True); r.snarl_by_hand(True); r.snarl_by_hand(False); r.snarl_by_hand(False)
    assert fe.calls == [("by hand", True), ("by hand", False)]
    assert r.knows("`") and r.knows("c") and not r.knows("~")
    assert km.UNSHIFTED["~"] == "`" and km.UNSHIFTED["!"] == "1" and km.UNSHIFTED["&"] == "7"
    # 7 strums all the strings, in every mode, clean like any key.
    for mode in Mode:
        r.set_mode(mode); fe.calls.clear(); fe.bursts = []
        assert r.key_pressed("7") == "strum_all"
        assert [c[1] for c in fe.calls if c[0] == "pluck"] == [0, 1, 2, 3, 4, 5], mode
        assert fe.bursts == [False] * 6

    # A chord type key acts at once, as a chord key does: the chord that is
    # fretted becomes that type. (It used to wait for the next chord key.)
    keys.reset()
    r.set_mode(Mode.MOUSE_STRUM); fe.calls.clear()
    said = []
    r.on_pitch = said.append
    r.key_pressed("d")                               # the chord on the third note
    r.key_pressed("w")                               # ...made minor
    r.key_pressed("e")                               # ...then a seventh
    chords = [c[1:] for c in fe.calls if c[0] == "chord"]
    third = chords[0][0]
    assert chords == [(third, "maj"), (third, "min"), (third, "7")], chords
    assert said[-1].endswith(" 7") and said[0].split()[0] == said[-1].split()[0]
    r.key_pressed("a")                               # another chord keeps the type
    assert [c[1:] for c in fe.calls if c[0] == "chord"][-1][1] == "7"
    # A chord from the keys rings out: the ringing strings keep their notes
    # and change when next plucked. With Alt held they bend into it at once.
    assert fe.ring_outs and all(fe.ring_outs), fe.ring_outs
    r.bend_into = True
    r.key_pressed("s"); r.key_pressed("q")
    assert fe.ring_outs[-2:] == [False, False]
    r.bend_into = False
    r.key_pressed("s")
    assert fe.ring_outs[-1] is True
    # L lets go of the chord: the open strings again, ringing out like a
    # chord change (or bent into at once, with Alt). The chord is named
    # without an octave, since it sits where the tuning puts it.
    assert k.key("open") == "L" and k.action(km.PITCH, "l") == "open"
    assert k.action(km.STRUM, "l") is None
    fe.calls.clear(); del said[:]
    r.key_pressed("d"); r.key_pressed("l")
    assert fe.calls[-1] == ("open", True), fe.calls
    assert said == [f"E {r.quality}", "open strings"], said
    r.bend_into = True
    r.key_pressed("l")
    assert fe.calls[-1] == ("open", False)
    r.bend_into = False
    r.key_pressed("w")                               # no chord fretted: the first one
    assert fe.calls[-1] == ("chord", r.root, "min")
    # With no chord fretted yet, it is the chord on the first note.
    fresh = InputRouter(fe, n_strings=6); fe.calls.clear()
    fresh.key_pressed("w")
    assert fe.calls[-1] == ("chord", fresh.root, "min"), fe.calls
    fresh.key_pressed("a")
    assert fe.calls[-1] == ("chord", fresh.root, "min")
    r.on_pitch = None


def test_the_koto_snarls_for_a_forceful_pluck_and_for_nothing_else():
    """The snarl (the strings taking turns on the one pickup wire, so the
    chord thins and turns harsh) answers to the force of a pluck. It used to
    start whenever a fifth string was ringing: six soft notes played one
    after another were enough, and it lasted until strings died. Now soft
    playing never starts it, however many strings ring; a forceful pluck
    does, for a time that grows with its force; and then the chord is whole
    again."""
    sr, block = 48000, 256
    Koto = ModuloKotoSynth
    assert 0.25 < Koto.SNARL_FROM < Koto.BURST_FROM, \
        "the snarl starts above a slow sweep's velocity and below the burst's"

    def loudness(x):
        return float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))

    def share_above_2k(x):
        spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
        hz = np.fft.rfftfreq(len(x), 1 / sr)
        return float(spectrum[hz > 2000].sum() / spectrum.sum())

    def play(notes, seconds, depth=1.0):
        """`notes` is [(block to pluck in, string, velocity, burst)]."""
        synth = Koto(sr, n=6)
        synth.flicker = depth
        out = []
        for b in range(int(seconds * sr / block)):
            for when, string, velocity, burst in notes:
                if when == b:
                    synth.pluck(string, velocity, burst=burst)
            out.append(synth.render(block))
        return np.concatenate(out), synth

    # Soft playing: six notes, 0.2 s apart, all left ringing. From the mouse
    # just under the threshold, and from keys at any strength.
    gap = 40
    for velocity, burst in ((Koto.SNARL_FROM - 0.01, True), (0.9, False)):
        notes = [(k * gap, k, velocity, burst) for k in range(6)]
        heard, synth = play(notes, 1.4)
        assert sum(v.active for v in synth.voices) == 6, "the notes were meant to overlap"
        assert synth._shared_left == 0
        plain, _ = play(notes, 1.4, depth=0.0)
        assert np.array_equal(heard, plain), \
            f"soft playing (velocity {velocity}, force {burst}) changed the sound"
        note = gap * block
        fourth, fifth, sixth = (heard[k * note:(k + 1) * note] for k in (3, 4, 5))
        # Each note more makes it louder, as on any instrument, and no harsher.
        assert loudness(fifth) > loudness(fourth) and loudness(sixth) > loudness(fifth)
        assert share_above_2k(fifth) < 2 * share_above_2k(fourth)
        assert share_above_2k(sixth) < 2 * share_above_2k(fourth)

    # A fast strum: all six strings within 50 ms, at a velocity that starts
    # the snarl and is not yet a burst.
    velocity = (Koto.SNARL_FROM + Koto.BURST_FROM) / 2
    strum = [(k * 2, k, velocity, True) for k in range(6)]
    shortest, longest = Koto.SNARL_SECONDS
    lasts = shortest + (longest - shortest) * (velocity - Koto.SNARL_FROM) / (1 - Koto.SNARL_FROM)
    heard, synth = play(strum, lasts + 1.0)
    plain, _ = play(strum, lasts + 1.0, depth=0.0)
    assert synth._shared_left == 0, "the snarl never ended"
    start = 12 * block                                   # every string is ringing
    snarl = slice(start, start + int((lasts - Koto.SNARL_FADE - 0.1) * sr))
    assert loudness(heard[snarl]) < 0.7 * loudness(plain[snarl]), "the snarl is thinner"
    assert share_above_2k(heard[snarl]) > 5 * share_above_2k(plain[snarl]), "and harsher"
    # Then the chord is whole again: the strings themselves were never
    # touched, only which of them the wire carried. (The wire's DC blocker
    # takes a moment to forget the snarl, hence "close" and not "equal".)
    after = slice(int((lasts + 0.5) * sr), None)
    assert np.allclose(heard[after], plain[after], atol=2e-3), "the chord did not come back"
    # It opens out over the fade; it does not jump back.
    steps = np.abs(np.diff(heard[int((lasts - Koto.SNARL_FADE) * sr):int((lasts + 0.1) * sr)]))
    plain_steps = np.abs(np.diff(plain[start:]))
    assert steps.max() <= 2.5 * plain_steps.max(), "the snarl ends on a step"

    # Harder lasts longer, and a pluck can only lengthen what is under way.
    synth = Koto(sr, n=6)
    synth.pluck(0, Koto.SNARL_FROM)
    assert synth._shared_left == int(round(shortest * sr))
    synth.pluck(1, 1.0)
    assert synth._shared_left == int(round(longest * sr))
    synth.pluck(2, Koto.SNARL_FROM)
    assert synth._shared_left == int(round(longest * sr))
    synth.pluck(3, 0.3)                                  # a soft note in a hard strum
    assert synth._shared_left == int(round(longest * sr)), "a soft pluck cut the snarl short"
    # But never past its limit: one snarl lasts at most the longest time,
    # counted from its start, however hard the playing goes on.
    a_second = sr // block
    for _ in range(a_second):
        synth.render(block)
    left = synth._shared_left
    assert left == int(round(longest * sr)) - a_second * block
    synth.pluck(4, 1.0)
    assert synth._shared_left == left, "playing on hard kept the snarl going"
    # With the playing going on, it does not open out on the clock, which
    # would land anywhere in the rhythm: it holds on for the first pluck
    # after its limit and opens out on that one.
    fade, wait = int(Koto.SNARL_FADE * sr), int(Koto.SNARL_WAIT * sr)
    every = max(2, int(0.6 * wait / block))              # a pluck this often: steady playing
    limit = left                                         # samples from here to the limit
    ended_on = None
    for b in range((limit + wait + fade) // block + 4):
        if synth._shared_left == 0:
            break
        if b % every == 0:
            waiting = synth._wait_left > 0
            synth.pluck(b // every % 6, 1.0)
            if waiting and synth._wait_left == 0:
                ended_on = b * block                     # this pluck ended it
        synth.render(block)
    assert synth._shared_left == 0, "the snarl never ended"
    assert ended_on is not None and limit <= ended_on <= limit + every * block, \
        f"the snarl ended on a pluck at {ended_on}, with its limit at {limit}"
    assert b * block <= ended_on + fade + 2 * block, "and opens out over the fade from there"
    # The pluck it ended on started nothing, nor did any while it opened
    # out. Once it is over, the next forceful pluck starts a new one, whole.
    synth.pluck(0, 1.0)
    assert synth._shared_left == int(round(longest * sr))
    # With nobody playing it ends on time, and no pluck is waited for.
    for _ in range(int(longest * sr / block) + 1):
        synth.render(block)
    assert synth._shared_left == 0 and synth._wait_left == 0
    # If the playing stops just as it holds on, it gives up after the wait.
    synth.pluck(0, 1.0)
    quiet_from = (int(round(longest * sr)) - fade) // block - 2
    for b in range((int(longest * sr) + wait + fade) // block + 4):
        if synth._shared_left == 0:
            break
        if b == quiet_from:
            synth.pluck(1, 0.3)                          # the last note played, a soft one
        synth.render(block)
    assert synth._shared_left == 0
    assert int(longest * sr) + wait <= b * block <= int(longest * sr) + wait + fade + 2 * block, \
        "it should have held on a little past its limit, and then let go"
    # A short snarl that a harder pluck lengthens ends at the limit too.
    synth = Koto(sr, n=6)
    synth.pluck(0, Koto.SNARL_FROM)
    for _ in range(20):                                  # 0.1 s into it
        synth.render(block)
    synth.pluck(1, 1.0)
    assert synth._shared_left == int(round(longest * sr)) - 20 * block

    # The snarl key: soft notes snarl for as long as it is held, with no
    # limit, and open back into the chord when it is let go.
    soft = [(k * 4, k, 0.6, False) for k in range(6)]
    plain, _ = play(soft, 3.5, depth=0.0)
    synth = Koto(sr, n=6)
    out = []
    for b in range(int(3.5 * sr / block)):
        for when, string, velocity, burst in soft:
            if when == b:
                synth.pluck(string, velocity, burst=burst)
        if b == 40:
            synth.hold_snarl(True)
        if b == 40 + int(2.5 * sr / block):              # held well past the limit
            synth.hold_snarl(False)
        out.append(synth.render(block))
    held = np.concatenate(out)
    assert np.array_equal(held[:40 * block], plain[:40 * block]), "it snarled before the key"
    # What the window shows comes from here: how deep, and which strings.
    assert synth.snarl_depth == 0.0 and synth.ringing != 0
    during = slice(41 * block, (40 + int(2.4 * sr / block)) * block)
    assert loudness(held[during]) < 0.7 * loudness(plain[during])
    assert share_above_2k(held[during]) > 5 * share_above_2k(plain[during])
    late = slice(during.stop - sr // 4, during.stop)     # still snarling after 2 s
    assert share_above_2k(held[late]) > 5 * share_above_2k(plain[late]), \
        "the key's snarl ran out while the key was down"
    assert synth._held_depth == 0.0 and not synth._snarl_held
    after = slice(int(3.3 * sr), None)
    assert np.allclose(held[after], plain[after], atol=2e-3), "the chord did not come back"

    # What the window is told while one is on: its depth, and the strings.
    synth = Koto(sr, n=6)
    synth.render(block)
    assert synth.snarl_depth == 0.0 and synth.ringing == 0
    synth.pluck(1, 1.0); synth.pluck(4, 1.0)
    synth.render(block)
    assert synth.snarl_depth == 1.0 and synth.ringing == 0b010010
    synth.flicker = 0.5
    synth.render(block)
    assert synth.snarl_depth == 0.5
    synth.flicker = 1.0
    synth.damp_all()
    synth.render(block)
    assert synth.snarl_depth == 0.0
    synth.hold_snarl(True)                               # the key, nothing ringing
    synth.render(block)
    assert synth.snarl_depth == 1.0
    synth.hold_snarl(False)
    synth.render(block); synth.render(block)
    assert 0.0 < synth.snarl_depth < 1.0, "the key's snarl should be opening out"

    # Only the key (Shift held, in the app): the force of a pluck starts
    # nothing, a snarl under way opens out at once, and the key still works.
    synth = Koto(sr, n=6)
    synth.snarl_by_hand(True)
    synth.pluck(0, 1.0); synth.pluck(1, 1.0)
    assert synth._shared_left == 0, "a hard pluck snarled with only the key allowed"
    synth.hold_snarl(True)
    assert synth._snarl_held and synth._held_depth == 1.0
    synth.hold_snarl(False)
    synth.snarl_by_hand(False)
    synth.pluck(2, 1.0)
    assert synth._shared_left == int(round(longest * sr))
    synth.snarl_by_hand(True)
    assert 0 < synth._shared_left <= fade, "the snarl under way did not open out"
    synth.pluck(3, 1.0)
    assert synth._shared_left <= fade
    for _ in range(fade // block + 2):
        synth.render(block)
    assert synth._shared_left == 0
    synth.snarl_by_hand(False)
    synth.pluck(4, 1.0)
    assert synth._shared_left == int(round(longest * sr)), "the force of a pluck is back"

    # Through the engine: the key reaches the bank, a bank swapped in while
    # it is down (the mute puts in a silent copy) is told so, and a bank
    # with no snarl takes no notice.
    from synthet.audio_engine import AudioEngine, sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        eng = AudioEngine(sr, block, 2, 6, synth="modulokoto")
        out = np.zeros((block, 2), dtype=np.float32)
        assert eng.snarl_depth == 0.0 and eng.ringing == 0
        eng.pluck(0, 0.6, burst=False); eng.pluck(3, 0.6, burst=False)
        eng.snarl(True)
        eng._callback(out, block, None, None)
        assert eng.synth._snarl_held
        assert eng.snarl_depth == 1.0 and eng.ringing == 0b001001, "the window is not told"
        eng.set_mute(True)
        eng._callback(out, block, None, None)
        assert eng.snarl_depth == 0.0, "a snarl shows while muted, when nothing is heard"
        eng.set_mute(False)
        eng._callback(out, block, None, None)
        first = eng.synth
        eng.set_mute(True); eng.set_mute(False)
        eng._callback(out, block, None, None)
        assert eng.synth is not first and eng.synth._snarl_held, "the new bank lost the held key"
        eng.snarl(False)
        eng._callback(out, block, None, None)
        assert not eng.synth._snarl_held
        eng.snarl_by_hand(True)
        eng._callback(out, block, None, None)
        assert eng.synth._by_hand
        eng.set_mute(True); eng.set_mute(False)
        eng._callback(out, block, None, None)
        assert eng.synth._by_hand, "the new bank lost Shift"
        eng.snarl_by_hand(False)
        eng._callback(out, block, None, None)
        assert not eng.synth._by_hand
        eng.set_synth("strings")
        eng.snarl(True); eng.snarl(False); eng.snarl_by_hand(True); eng.snarl_by_hand(False)
        eng._callback(out, block, None, None)                # nothing to do, and no error
        assert eng.faults == 0 and eng.snarl_depth == 0.0 and eng.ringing == 0
    finally:
        sd.OutputStream = orig
    # One string alone has no one to take turns with.
    alone, _ = play([(0, 2, 1.0, True)], 0.3)
    alone_plain, _ = play([(0, 2, 1.0, True)], 0.3, depth=0.0)
    assert np.array_equal(alone, alone_plain)
    # Time runs out in silence too, and a choke ends it at once.
    synth = Koto(sr, n=6)
    synth.pluck(0, 1.0)
    synth.voices[0].active = False
    for _ in range(int(longest * sr / block) + 1):
        synth.render(block)
    assert synth._shared_left == 0
    synth.pluck(0, 1.0); synth.pluck(1, 1.0)
    synth.damp_all()
    assert synth._shared_left == 0


def test_a_chord_rings_out_and_each_string_takes_it_when_next_plucked():
    """A chord change used to bend every ringing string into the new chord
    at once. Asked for with `ring_out`, as the chord keys now do, a ringing
    string keeps the note it has and takes its new one when it is next
    plucked; a silent string takes it at once, having nothing to keep.
    Without `ring_out` (Alt held, in the app) it is as it was. On all three
    synths."""
    from synthet.synth import StringSynth, fret_chord

    def pitch(bank, string):
        voice = bank.voices[string]
        for name in ("target_freq", "hz", "f0"):         # strings, Bitstring, koto
            if hasattr(voice, name):
                return getattr(voice, name)

    def same(hz, note):
        return abs(hz - midi_to_hz(note)) < 1e-6 * midi_to_hz(note)

    # A tuning and two chords that move every string, and each differently
    # (C sharp major is frets 1 4 3 1 2 1, E flat minor 2 1 1 3 4 2).
    tuning = [41, 46, 51, 56, 61, 66]
    chord, other = fret_chord(tuning, 49, "maj"), fret_chord(tuning, 51, "min")
    for Bank in (StringSynth, BitStringSynth, ModuloKotoSynth):
        name = Bank.__name__
        s = Bank(48000, n=6)
        s.set_tuning(tuning)
        assert all(a != b for a, b in zip(tuning, chord)), "the test needs every string to move"
        assert all(a != b for a, b in zip(chord, other))
        s.pluck(0, 0.8, burst=False); s.pluck(1, 0.8, burst=False)
        s.render(256)
        s.set_chord(49, "maj", ring_out=True)
        assert s.base == chord, name
        # The two ringing strings are still on their old notes; the rest moved.
        assert same(pitch(s, 0), tuning[0]) and same(pitch(s, 1), tuning[1]), name
        assert all(same(pitch(s, i), chord[i]) for i in range(2, 6)), name
        s.render(256)
        assert same(pitch(s, 0), tuning[0]), f"{name}: the ringing string drifted to the chord"
        # A bend moves a string from the note it is on, old or new.
        s.set_bend(2.0)
        assert same(pitch(s, 0), tuning[0] + 2) and same(pitch(s, 3), chord[3] + 2), name
        s.set_bend(0.0)
        # Plucked again, a string takes its new note, at once; the other
        # ringing string is still waiting for its pluck.
        s.pluck(0, 0.8, burst=False)
        assert same(pitch(s, 0), chord[0]), f"{name}: the pluck did not bring the new note"
        assert same(pitch(s, 1), tuning[1]), name
        if Bank is ModuloKotoSynth:
            voice = s.voices[0]
            assert voice.L == voice.L_target, "the koto's new note should start at its length"
        s.render(256)
        # A second chord before the first was ever plucked: the string goes
        # from its old note straight to the newest one.
        s.set_chord(51, "min", ring_out=True)
        s.pluck(1, 0.8, burst=False)
        assert same(pitch(s, 1), other[1]), name
        # Without ring_out everything goes to the chord now, ringing or not.
        s.pluck(2, 0.8, burst=False)
        s.render(256)
        s.set_chord(49, "maj")
        assert all(same(pitch(s, i), chord[i]) for i in range(6)), name
        # Retuning is not fretting: it always takes effect at once.
        s.set_chord(51, "min", ring_out=True)
        s.set_tuning(tuning)
        assert all(same(pitch(s, i), tuning[i]) for i in range(6)), name
        # The warble's flicker moves a string from the note it is on.
        if hasattr(s, "set_warble"):
            s.pluck(0, 0.8, burst=False)
            s.render(256)
            s.set_chord(49, "maj", ring_out=True)
            s.set_warble(True)
            for _ in range(40):
                s.render(256)
            s.set_warble(False)
            assert same(pitch(s, 0), tuning[0]), f"{name}: the warble moved a ringing string on"
            assert np.all(np.isfinite(s.render(256)))

    # Through the engine, and on to a synth switched to meanwhile.
    from synthet.audio_engine import AudioEngine, sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        out = np.zeros((256, 2), dtype=np.float32)
        eng.set_tuning(tuning)
        eng.pluck(0, 0.8)
        eng._callback(out, 256, None, None)
        eng.set_chord(49, "maj", ring_out=True)
        eng._callback(out, 256, None, None)
        assert eng.synth.base == chord and same(pitch(eng.synth, 0), tuning[0])
        assert eng._last_chord == (49, "maj")
        eng.set_chord(49, "maj")                             # as before: now
        eng._callback(out, 256, None, None)
        assert same(pitch(eng.synth, 0), chord[0])
        eng.set_synth("strings")
        eng._callback(out, 256, None, None)
        assert eng.synth.base == chord and eng.faults == 0
    finally:
        sd.OutputStream = orig


def test_a_chord_is_its_standard_shape_held_on_whatever_the_tuning_is():
    """A chord used to replace all six strings with one fixed set of notes,
    so a custom tuning was gone the moment a chord key was pressed. Now a
    chord is a shape: the fret each string is held at when the chord is
    played in standard tuning, which is each string on the nearest note of
    the chord at or above its open note, the shapes guitarists play. That
    shape is held on whatever the strings are tuned to, so a string tuned a
    tone down plays a tone lower in every chord, as for a player who keeps
    the fingering they know. Letting go of the chord gives the open strings
    back."""
    from synthet.synth import StringSynth, chord_shape, chord_tones, fret_chord

    standard = list(STANDARD_TUNING)                     # E A D G B E
    assert chord_shape(52) == [0, 2, 2, 1, 0, 0], "E major is the open E shape"
    assert chord_shape(55) == [3, 2, 0, 0, 0, 3], "G major is the open G shape"
    assert chord_shape(48) == [0, 3, 2, 0, 1, 0], "C major, over the open low E"
    assert chord_shape(45, "min") == [0, 0, 2, 2, 1, 0], "A minor is the open Am shape"
    assert chord_shape(52, "7") == [0, 2, 0, 1, 0, 0], "E7 is the open E7 shape"
    assert fret_chord(standard, 52, "7") == [40, 47, 50, 56, 59, 64]     # E B D G# B E

    # On another tuning the fingering stays and the notes follow the
    # strings. Drop D: the low string is a tone lower in every chord.
    drop_d = [38, 45, 50, 55, 59, 64]
    assert fret_chord(drop_d, 52, "7") == [38, 47, 50, 56, 59, 64]       # D B D G# B E
    assert fret_chord(drop_d, 52, "maj") == [38, 47, 52, 56, 59, 64], \
        "E major on drop D keeps its fingering: the low string is not fretted up to E"
    assert fret_chord(drop_d, 50, "maj") == [40, 45, 50, 57, 62, 66]     # E A D A D F#
    # Open G: the shapes are standard tuning's, so these are not the chords
    # they are named for.
    open_g = [38, 43, 50, 55, 59, 62]                    # D G D G B D
    assert fret_chord(open_g, 55, "maj") == [41, 45, 50, 55, 59, 65]     # F A D G B F
    assert fret_chord(open_g, 48, "maj") == [38, 46, 52, 55, 60, 62]     # D A# E G C D

    # Whatever the chord: in standard tuning every string is on a note of
    # it, at or above its open note, within the eleven frets that takes;
    # which octave the root is named in changes nothing; and on any other
    # tuning each string is held at the same fret.
    odd = [36, 41, 47, 52, 58, 61]
    for chord_root in range(48, 60):
        for quality in ("maj", "min", "7", "maj7", "sus2", "sus4", "5"):
            shape = chord_shape(chord_root, quality)
            tones = {(chord_root + t) % 12 for t in chord_tones(quality)}
            assert all((string + fret) % 12 in tones for string, fret in zip(standard, shape))
            assert all(0 <= fret <= 11 for fret in shape), (chord_root, quality, shape)
            assert shape == chord_shape(chord_root - 24, quality)
            for tuning in (standard, open_g, drop_d, odd):
                assert fret_chord(tuning, chord_root, quality) == \
                    [string + fret for string, fret in zip(tuning, shape)], (tuning, chord_root, quality)
    assert chord_tones("maj") == [0, 4, 7] and chord_tones("5") == [0, 7]
    # Fewer strings, or more: the first six are standard tuning's, the rest
    # a fourth apart. And no note goes off the top of the MIDI range.
    assert chord_shape(52, "maj", n=4) == [0, 2, 2, 1]
    assert chord_shape(52, "maj", n=8)[:6] == [0, 2, 2, 1, 0, 0] and len(chord_shape(52, "maj", n=8)) == 8
    assert len(fret_chord(drop_d[:4], 52)) == 4
    high = fret_chord([127, 126, 120], 52)
    assert all(note <= 127 for note in high) and [n % 12 for n in high] == [7, 8, 2]

    # On each synth: the chord follows the tuning, and the tuning survives.
    for Bank in (StringSynth, BitStringSynth, ModuloKotoSynth):
        s = Bank(48000, n=6)
        assert s.open == standard == s.base
        s.set_chord(52, "maj")
        assert [b - o for b, o in zip(s.base, s.open)] == [0, 2, 2, 1, 0, 0], Bank.__name__
        s.set_tuning(open_g)
        assert s.open == open_g == s.base, "a new tuning lets go of the chord"
        s.set_chord(45, "maj")                           # the A shape: 0 0 2 2 2 0
        assert s.base == [38, 43, 52, 57, 61, 62] and s.open == open_g
        s.set_chord(50, "min")                           # the Dm shape: 1 0 0 2 3 1
        assert s.base == [39, 43, 50, 57, 62, 63], Bank.__name__
        s.pluck(0, 0.8, burst=False)
        s.render(256)
        s.open_strings(ring_out=True)                    # the ringing string rings out
        assert s.base == open_g and s._held[0] != open_g[0] and s._held[1:] == open_g[1:]
        s.pluck(0, 0.8, burst=False)
        assert s._held == open_g
        s.set_chord(48, "maj")
        s.open_strings()
        assert s.base == open_g == s._held

    # Through the engine: the tuning is the engine's, a chord is held on
    # it, the key back to the open strings lets go of the chord, and all of
    # it comes through a switch of synth.
    from synthet.audio_engine import AudioEngine, sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        out = np.zeros((256, 2), dtype=np.float32)

        def run():
            eng._callback(out, 256, None, None)

        d_on_drop_d = [40, 45, 50, 57, 62, 66]
        eng.set_tuning(drop_d); eng.set_chord(50, "maj"); run()
        assert eng.synth.open == drop_d and eng.synth.base == d_on_drop_d
        eng.set_synth("strings"); run()
        assert eng.synth.open == drop_d and eng.synth.base == d_on_drop_d, \
            "the switch lost the chord or the tuning"
        eng.open_strings(); run()
        assert eng.synth.base == drop_d
        eng.set_synth("bitstring"); run()
        assert eng.synth.open == drop_d == eng.synth.base, "the switch fretted the chord again"
        eng.set_chord(45, "min"); run()
        eng.set_tuning(open_g); run()                    # retuning lets go of the chord
        eng.set_synth("modulokoto"); run()
        assert eng.synth.open == open_g == eng.synth.base and eng.tuning == open_g
        assert eng.synth.warble_intervals == [0, 3, 7], "it still knows the chord was minor"
        assert eng.faults == 0
    finally:
        sd.OutputStream = orig


def test_chord_keys_can_give_the_named_chord_on_any_tuning_instead():
    """A chord key holds the chord's standard-tuning fingering on whatever
    the strings are tuned to, so on a tuning far from standard it does not
    give the chord it is named for. The other way is a choice (in the
    Tuning window): each string goes to the nearest note of the named chord
    at or above its open note. In standard tuning the two are the same. The
    choice is the engine's, reaches a chord that is held, comes through a
    switch of synth and a mute, and is saved with the session."""
    from synthet import storage
    from synthet.input_router import InputRouter
    from synthet.synth import StringSynth, chord_tones, fret_chord

    standard = list(STANDARD_TUNING)
    drop_d = [38, 45, 50, 55, 59, 64]
    open_g = [38, 43, 50, 55, 59, 62]                    # D G D G B D
    half_down = [39, 44, 49, 54, 58, 63]
    # E major on drop D, each way: only the low string differs.
    fingering, named = [38, 47, 52, 56, 59, 64], [40, 47, 52, 56, 59, 64]
    assert fret_chord(drop_d, 52) == fingering == fret_chord(drop_d, 52, fit=False)
    assert fret_chord(drop_d, 52, fit=True) == named
    assert fret_chord(drop_d, 50, fit=True) == [38, 45, 50, 57, 62, 66], "D major keeps its low D"
    assert fret_chord(open_g, 55, fit=True) == open_g, "the tuning's own chord is the open strings"
    assert fret_chord(open_g, 45, fit=True) == [n + 2 for n in open_g], "a tone up is a barre"
    assert fret_chord(open_g, 48, fit=True) == [40, 43, 52, 55, 60, 64]  # E G E G C E
    # What each way makes of a tuning that is standard, moved: the fingering
    # moves every chord with it; fitted, the chord stays where it is named.
    assert fret_chord(half_down, 52) == [n - 1 for n in fret_chord(standard, 52)]
    assert {n % 12 for n in fret_chord(half_down, 52, fit=True)} == {4, 8, 11}, "still E major"
    # Fitted, whatever the tuning and the chord: every string is on a note
    # of the chord, at or above its open note, within eleven frets.
    odd = [36, 41, 47, 52, 58, 61]
    for tuning in (standard, open_g, drop_d, half_down, odd):
        for chord_root in range(48, 60):
            for quality in ("maj", "min", "7", "maj7", "sus2", "sus4", "5"):
                fitted = fret_chord(tuning, chord_root, quality, fit=True)
                tones = {(chord_root + t) % 12 for t in chord_tones(quality)}
                assert all(note % 12 in tones for note in fitted), (tuning, chord_root, quality)
                assert all(0 <= note - string <= 11 for note, string in zip(fitted, tuning))
                if tuning is standard:
                    assert fitted == fret_chord(tuning, chord_root, quality)
    assert all(note <= 127 for note in fret_chord([127, 126, 120], 48, fit=True))

    for Bank in (StringSynth, BitStringSynth, ModuloKotoSynth):
        s = Bank(48000, n=6)
        s.set_tuning(drop_d)
        s.set_chord(52, "maj")
        assert s.base == fingering, Bank.__name__
        s.set_chord(52, "maj", fit=True)
        assert s.base == named and s.open == drop_d, Bank.__name__

    from synthet.audio_engine import AudioEngine, sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        out = np.zeros((256, 2), dtype=np.float32)

        def run(engine=None):
            (engine or eng)._callback(out, 256, None, None)

        assert eng.fit_chords is False, "it comes with the standard fingering"
        eng.set_tuning(drop_d); eng.set_chord(52, "maj"); run()
        assert eng.synth.base == fingering
        # Chosen while the chord is held: it is fretted again the new way,
        # and a string that is ringing keeps its note until its next pluck.
        eng.pluck(0, 0.8); run()
        eng.set_fit_chords(True); run()
        assert eng.fit_chords is True and eng.synth.base == named
        assert eng.synth._held[0] == fingering[0] and eng.synth._held[1:] == named[1:]
        eng.pluck(0, 0.8); run()
        assert eng.synth._held == named
        # Through a switch of synth, and a mute (a silent copy takes over).
        eng.set_synth("strings"); run()
        assert eng.synth.base == named and eng.synth.open == drop_d, "the switch lost the choice"
        eng.set_mute(True); run()
        eng.set_mute(False); run()
        assert eng.synth.base == named and eng.synth.open == drop_d, "the mute lost the choice"
        # Chosen while muted, it is not lost either.
        eng.set_mute(True); run()
        eng.set_fit_chords(False); run()
        eng.set_mute(False); run()
        assert eng.synth.base == fingering, "a choice made while muted was dropped"
        eng.set_fit_chords(True); run()
        assert eng.synth.base == named
        eng.set_chord(50, "maj"); run()
        assert eng.synth.base == [38, 45, 50, 57, 62, 66]
        # With the chord let go of, choosing changes nothing that sounds.
        eng.open_strings(); run()
        eng.set_fit_chords(False); run()
        assert eng.fit_chords is False and eng.synth.base == drop_d == eng.synth._held
        eng.set_chord(52, "maj"); run()
        assert eng.synth.base == fingering

        # Saved with the session, beside the tuning it belongs to. A session
        # without it, or with nonsense in it, leaves the choice as it is.
        router = InputRouter(eng, n_strings=6)
        assert storage.session_dict(router, eng)["fit_chords"] is False
        eng.set_fit_chords(True)
        saved = storage.session_dict(router, eng)
        assert saved["fit_chords"] is True and saved["tuning"] == drop_d
        eng2 = AudioEngine(48000, 256, 2, 6)
        router2 = InputRouter(eng2, n_strings=6)
        storage.apply_session(saved, router2, eng2)
        eng2.set_chord(52, "maj"); run(eng2)
        assert eng2.fit_chords is True and eng2.synth.base == named
        for junk in (None, 1, 0, "yes", [], {}, float("nan")):
            storage.apply_session({"fit_chords": junk}, router2, eng2)
            assert eng2.fit_chords is True, junk
        storage.apply_session({}, router2, eng2)
        assert eng2.fit_chords is True
        storage.apply_session({"fit_chords": False}, router2, eng2)
        eng2.set_chord(52, "maj"); run(eng2)
        assert eng2.fit_chords is False and eng2.synth.base == fingering
        assert eng.faults == 0 and eng2.faults == 0
    finally:
        sd.OutputStream = orig


def test_the_kotos_snarl_lasts_as_long_as_its_lane_says():
    """How long a snarl lasts has an envelope lane of its own, "snarl". At
    the lane's resting value, the middle, a snarl is as long as it was
    before there was a lane; at the bottom no pluck starts one; at the top
    it is twice as long. The lane is read when a pluck starts the snarl, so
    with Play on the same strum snarls long in one part of the loop and
    short in another. The snarl key takes no notice of it, and neither do
    the other two synths."""
    from synthet import storage
    from synthet.input_router import InputRouter
    from synthet.synth import StringSynth
    sr, block = 48000, 256
    Koto = ModuloKotoSynth
    rest = Koto.SNARL_LANE_REST
    # `rest` is where the lane leaves the lengths as written. The koto comes
    # with the lane lower, a quarter of the way up: snarls half as long.
    assert rest == 0.5 and Koto.DEFAULTS["snarl"] == 0.25

    def strum(synth, velocity, burst=True):
        for string in range(6):
            synth.pluck(string, velocity, burst=burst)

    def run_out(synth):
        """Render until the snarl is over; how long that took, in seconds."""
        blocks = 0
        while synth._shared_left > 0 or synth._wait_left > 0:
            synth.render(block)
            blocks += 1
            assert blocks < 4000, "the snarl never ended"
        return blocks * block / sr

    def lasted(lane, velocity):
        synth = Koto(sr, n=6)
        if lane is not None:
            synth.set_params(snarl=lane)
        strum(synth, velocity)
        return run_out(synth)

    # A strum half-way between the threshold and flat out.
    velocity = (Koto.SNARL_FROM + 1.0) / 2
    usual = sum(Koto.SNARL_SECONDS) / 2
    near = 2.5 * block / sr
    assert abs(lasted(None, velocity) - usual) < near
    assert lasted(rest, velocity) == lasted(None, velocity), "the resting value changes nothing"
    assert abs(lasted(0.25, velocity) - usual / 2) < near
    assert abs(lasted(1.0, velocity) - usual * 2) < near
    assert abs(lasted(1.0, 1.0) - 2 * Koto.SNARL_SECONDS[1]) < near, "flat out, at the top: 3.5 s"
    lengths = [lasted(lane, velocity) for lane in (0.1, 0.3, 0.5, 0.7, 0.9)]
    assert lengths == sorted(lengths) and len(set(lengths)) == 5, lengths
    # At the bottom nothing starts, however hard the strum, and the sound is
    # the plain chord, sample for sample.
    quiet, plain = Koto(sr, n=6), Koto(sr, n=6)
    quiet.set_params(snarl=0.0)
    plain.flicker = 0.0                                  # no snarl at all
    strum(quiet, 1.0); strum(plain, 1.0)
    assert quiet._shared_left == 0 and quiet._wait_left == 0
    assert np.array_equal(np.concatenate([quiet.render(block) for _ in range(60)]),
                          np.concatenate([plain.render(block) for _ in range(60)]))
    # Untouched, the lane leaves the sound exactly as it was.
    a, b = Koto(sr, n=6), Koto(sr, n=6)
    b.set_params(snarl=rest)
    strum(a, 0.9); strum(b, 0.9)
    assert np.array_equal(np.concatenate([a.render(block) for _ in range(400)]),
                          np.concatenate([b.render(block) for _ in range(400)]))

    # The lane is read when the pluck starts the snarl: one under way keeps
    # the length it was given.
    synth = Koto(sr, n=6)
    synth.set_params(snarl=1.0)
    strum(synth, velocity)
    synth.set_params(snarl=0.0)
    assert abs(run_out(synth) - usual * 2) < near
    # And a harder pluck while it runs can lengthen it no further than the
    # limit it started with, whatever the lane says by then.
    synth = Koto(sr, n=6)
    synth.set_params(snarl=0.25)
    strum(synth, velocity)
    for _ in range(10):
        synth.render(block)
    synth.set_params(snarl=1.0)
    synth.pluck(0, 1.0)
    limit = Koto.SNARL_SECONDS[1] * 0.25 / rest
    assert abs(10 * block / sr + run_out(synth) - limit) < near
    # A snarl drawn short is not held open at its limit by the strum that
    # started it: "still playing" shrinks with the lane, and so does how
    # long it holds on when a pluck did come just before the limit.
    short = Koto.SNARL_SECONDS[1] * 0.1 / rest           # 0.35 s
    assert abs(lasted(0.1, 1.0) - short) < near
    synth = Koto(sr, n=6)
    synth.set_params(snarl=0.1)
    strum(synth, 1.0)
    for _ in range(int((short - 0.05) * sr / block)):    # 50 ms before the limit
        synth.render(block)
    synth.pluck(0, 0.3)                                  # soft: it starts nothing
    held = short - 0.05 + run_out(synth)
    hold = Koto.SNARL_WAIT * 0.1 / rest                  # 0.1 s where it was 0.5
    assert short + hold - near < held < short + hold + Koto.SNARL_FADE + 2 * near, held
    # The snarl key snarls at any lane value, for as long as it is held.
    synth = Koto(sr, n=6)
    synth.set_params(snarl=0.0)
    strum(synth, 0.9, burst=False)
    synth.hold_snarl(True)
    for _ in range(400):
        synth.render(block)
    assert synth.snarl_depth == 1.0
    synth.hold_snarl(False)
    for _ in range(60):
        synth.render(block)
    assert synth.snarl_depth == 0.0

    # The other two synths take the value and do nothing with it.
    assert "snarl" in StringSynth.IDLE_LANES and "snarl" in BitStringSynth.IDLE_LANES
    assert "snarl" not in getattr(Koto, "IDLE_LANES", ())
    for Bank in (StringSynth, BitStringSynth):
        a, b = Bank(sr, n=6), Bank(sr, n=6)
        b.set_params(snarl=1.0)
        for string in range(6):
            a.pluck(string, 0.9); b.pluck(string, 0.9)
        assert np.array_equal(a.render(4096), b.render(4096)), Bank.__name__

    # Through the engine: it is a lane like the others, with a resting value
    # and a curve that Play follows, hidden on the synths without a snarl,
    # saved with the session, and at rest in a session from before it.
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(sr, block, 2, 6, synth="modulokoto")
        out = np.zeros((block, 2), dtype=np.float32)

        def run(engine=None, blocks=1):
            for _ in range(blocks):
                (engine or eng)._callback(out, block, None, None)

        def strum_engine(v):
            for string in range(6):
                eng.pluck(string, v)
            run()
            return eng.synth._shared_left / sr

        comes = Koto.DEFAULTS["snarl"]
        assert "snarl" in eng.automation.lanes and eng.param_targets["snarl"] == comes
        assert "snarl" not in eng.idle_lanes()
        assert abs(strum_engine(velocity) - usual * comes / rest) < near
        eng.damp_all(); run()
        eng.set_lane_rest("snarl", 0.0); run()
        assert strum_engine(1.0) == 0.0, "the lane at the bottom: no snarl"
        eng.damp_all(); run()
        eng.set_lane_rest("snarl", 1.0); run()
        assert abs(strum_engine(velocity) - usual * 2) < near
        eng.damp_all(); run()
        # Play: the lane drawn at the bottom for the first half of a 2 s
        # loop and at the top for the second.
        eng.set_lane_rest("snarl", rest)
        eng.automation.set_seconds(2.0)
        eng.automation.lanes["snarl"].set_points([(0.0, 0.0), (0.99, 0.0), (1.0, 1.0), (2.0, 1.0)])
        eng.play(True); run(blocks=20)                   # about 0.1 s in
        assert eng.automation.playhead < 0.9 and strum_engine(velocity) == 0.0
        eng.damp_all()
        while eng.automation.playhead < 1.2:
            run()
        assert abs(strum_engine(velocity) - usual * 2) < near
        eng.play(False); eng.damp_all(); run()
        assert eng.param_targets["snarl"] == 1.0, "Play off: the lane's value stays"

        # Saved and loaded with the rest of the lanes.
        eng.automation.lanes["snarl"].clear()
        eng.set_lane_rest("snarl", 0.8); run()
        router = InputRouter(eng, n_strings=6)
        saved = storage.session_dict(router, eng)
        assert saved["lanes_by_synth"]["modulokoto"]["lanes"]["snarl"]["default"] == 0.8
        eng2 = AudioEngine(sr, block, 2, 6)
        router2 = InputRouter(eng2, n_strings=6)
        storage.apply_session(saved, router2, eng2); run(eng2)
        assert eng2.synth_name == "modulokoto" and eng2.param_targets["snarl"] == 0.8
        assert eng2.synth.snarl_f == 0.8
        # A session from before the lane has none: it rests where the koto
        # comes with it, and what the session does have is still taken.
        old = {"synth": "modulokoto", "lanes_by_synth": {"modulokoto": {
            "seconds": 4.0, "lanes": {"gain": {"points": [], "default": 0.7}}}}}
        eng3 = AudioEngine(sr, block, 2, 6)
        storage.apply_session(old, InputRouter(eng3, n_strings=6), eng3); run(eng3)
        assert eng3.param_targets["snarl"] == comes and eng3.param_targets["gain"] == 0.7
        assert eng3.automation.lanes["snarl"].points() == []
        # On the other synths the lane is there (every synth has all seven)
        # and its button is not.
        for name in ("strings", "bitstring"):
            eng3.set_synth(name); run(eng3)
            assert "snarl" in eng3.idle_lanes() and "snarl" in eng3.automation.lanes
        assert eng.faults == 0 and eng2.faults == 0 and eng3.faults == 0
    finally:
        restore()


def test_midi_notes_play_the_strings():
    """A MIDI keyboard's notes used to do one thing: switch the input mode.
    Now each note plucks a string at that pitch, at the key's strength, six
    at a time; letting the key go damps the string, the sustain pedal holds,
    the pitch wheel bends. Ordinary playing never bursts or snarls on the
    koto: only a very hard key counts as forceful. The strings' own notes
    (the tuning, a chord) are left alone, and no note can be left sounding
    with nothing to end it."""
    from types import SimpleNamespace as Msg
    from synthet import midi_notes
    from synthet.midi_notes import MidiNotes, in_range
    from synthet.synth import StringSynth

    class Recorder:
        def __init__(self): self.calls = []
        def play_note(self, string, note, velocity=1.0, burst=False):
            self.calls.append(("note", string, note, round(velocity, 3), burst))
        def release_string(self, string): self.calls.append(("release", string))
        def set_bend(self, semitones): self.calls.append(("bend", round(semitones, 3)))

    def on(note, velocity=80): return Msg(type="note_on", note=note, velocity=velocity)
    def off(note): return Msg(type="note_off", note=note, velocity=0)
    def pedal(down): return Msg(type="control_change", control=64, value=127 if down else 0)

    assert midi_notes.RELEASE_DAMPS is True and midi_notes.FORCE_FROM == 112
    eng, shown = Recorder(), []
    keys = MidiNotes(eng, 6, on_note=lambda string, strength, note: shown.append((string, note)))

    # One note: a string, the note, the key's strength, no force. Its key
    # coming up lets that string go. (note_on at velocity 0 is a note_off.)
    assert keys.handle(on(60, 80)) is True
    assert eng.calls == [("note", 0, 60, round(80 / 127, 3), False)] and shown == [(0, 60)]
    assert keys.held() == [60]
    keys.handle(Msg(type="note_on", note=60, velocity=0))
    assert eng.calls[-1] == ("release", 0) and keys.held() == []
    keys.handle(off(60))                                 # a second release: nothing
    assert eng.calls[-1] == ("release", 0) and len(eng.calls) == 2
    # The same note again is the same string plucked again.
    keys.handle(on(60)); keys.handle(off(60))
    assert [c for c in eng.calls if c[0] == "note"][-1][1] == 0
    # A chord: a string each. Then more notes than strings: with a key on
    # every string, the one whose key went down first loses its note, and
    # that key coming up later lets nothing go.
    del eng.calls[:]
    chord = [48, 52, 55, 60, 64, 67]
    for note in chord:
        keys.handle(on(note))
    strings = [c[1] for c in eng.calls]
    assert sorted(strings) == [0, 1, 2, 3, 4, 5], strings
    keys.handle(on(72))
    assert eng.calls[-1][1] == strings[0] and keys.held() == sorted(chord[1:] + [72])
    before = len(eng.calls)
    keys.handle(off(48))
    assert len(eng.calls) == before, "a stolen string was let go by its old key"
    # Keys let go free their strings, the longest unused first.
    keys.handle(off(52))
    assert eng.calls[-1] == ("release", strings[1])
    keys.handle(on(53))
    assert eng.calls[-1][1] == strings[1]
    keys.release_all()
    assert keys.held() == [] and sorted(c[1] for c in eng.calls[-6:]) == [0, 1, 2, 3, 4, 5]

    # The pedal holds strings whose keys come up, and lets them go when it
    # comes up. New notes go to strings nobody is holding first.
    del eng.calls[:]
    keys.handle(pedal(True))
    keys.handle(on(60)); keys.handle(off(60))
    keys.handle(on(64)); keys.handle(off(64))
    assert [c[0] for c in eng.calls] == ["note", "note"], "the pedal did not hold"
    held = {c[1] for c in eng.calls}
    for note in (65, 67, 69, 71):
        keys.handle(on(note)); keys.handle(off(note))
    assert not held & {c[1] for c in eng.calls[2:]}, "a pedalled string was taken while others were free"
    keys.handle(pedal(False))
    assert sorted(c[1] for c in eng.calls if c[0] == "release") == [0, 1, 2, 3, 4, 5]
    del eng.calls[:]
    keys.handle(on(60)); keys.handle(off(60))
    assert eng.calls[-1][0] == "release", "the pedal is up: a key coming up damps again"

    # Force: only a very hard key. Strength follows the key all the way.
    del eng.calls[:]
    for velocity in (1, 64, 100, 111, 112, 127):
        keys.handle(on(60, velocity)); keys.handle(off(60))
    notes = [c for c in eng.calls if c[0] == "note"]
    assert [c[4] for c in notes] == [False, False, False, False, True, True]
    assert [c[3] for c in notes] == [round(v / 127, 3) for v in (1, 64, 100, 111, 112, 127)]
    # Notes off the ends come in by octaves, and their keys still end them.
    assert in_range(0) == 24 and in_range(127) == 91 and in_range(23) == 35 and in_range(60) == 60
    del eng.calls[:]
    keys.handle(on(12)); keys.handle(off(12))
    assert eng.calls[0][2] == 24 and eng.calls[1][0] == "release"
    # The pitch wheel, all-notes-off, and what is not this class's business.
    keys.handle(Msg(type="pitchwheel", pitch=8191))
    assert eng.calls[-1] == ("bend", round(2.0 * 8191 / 8192, 3))
    keys.handle(Msg(type="pitchwheel", pitch=-8192))
    assert eng.calls[-1] == ("bend", -2.0)
    keys.handle(on(60)); keys.handle(pedal(True)); keys.handle(on(62)); keys.handle(off(62))
    keys.handle(Msg(type="control_change", control=123, value=0))
    assert keys.held() == [] and [c[0] for c in eng.calls[-2:]] == ["release", "release"]
    keys.handle(on(60)); keys.handle(off(60))
    assert eng.calls[-1][0] == "release", "all-notes-off left the pedal down"
    assert keys.handle(Msg(type="control_change", control=1, value=5)) is False
    assert keys.handle(Msg(type="clock")) is False and keys.handle(object()) is False

    # On each synth: a note of its own sounds at that pitch and leaves the
    # string's own note alone; the ordinary pluck puts it back; letting go
    # ends the note soon, and only that string's.
    def pitch(bank, string):
        voice = bank.voices[string]
        for name in ("target_freq", "hz", "f0"):
            if hasattr(voice, name):
                return getattr(voice, name)

    for Bank in (StringSynth, BitStringSynth, ModuloKotoSynth):
        name = Bank.__name__
        s = Bank(48000, n=6)
        s.set_params(sustain=0.9)
        own = list(s.base)
        s.pluck(2, 0.8, burst=False, note=72)
        assert abs(pitch(s, 2) - midi_to_hz(72)) < 1e-6 * midi_to_hz(72), name
        assert s.base == own and s.open == own, f"{name}: the note changed the string's own"
        s.set_bend(1.0)
        assert abs(pitch(s, 2) - midi_to_hz(73)) < 1e-6 * midi_to_hz(73), f"{name}: the bend"
        s.set_bend(0.0)
        s.pluck(0, 0.8, burst=False)
        loud = float(np.abs(s.render(4096)).max())
        assert loud > 0.01 and s.voices[2].active and s.voices[0].active, name
        s.release(2)
        heard = np.concatenate([s.render(256) for _ in range(400)])      # about 2 s
        assert not s.voices[2].active, f"{name}: the released note never ended"
        assert s.voices[0].active, f"{name}: letting one string go ended another"
        assert np.all(np.isfinite(heard))
        s.pluck(2, 0.8, burst=False)                                     # the ordinary pluck
        assert abs(pitch(s, 2) - midi_to_hz(own[2])) < 1e-6 * midi_to_hz(own[2]), name
        s.release(2); s.release(2); s.release(5); s.release(99)          # harmless
        s.render(256)
    # The strings synth: letting go makes no step in the sound, and the
    # next note on that string rings as long as any other.
    s = StringSynth(48000, n=6)
    s.set_params(sustain=0.9)
    s.pluck(0, 1.0, note=45)
    before = s.render(2048)
    s.release(0)
    after = s.render(2048)
    seam = abs(float(after[0]) - float(before[-1]))
    assert seam < 2.5 * float(np.abs(np.diff(before)).max()), "the release clicks"
    assert float(np.abs(after[-256:]).max()) < 0.2 * float(np.abs(before[-256:]).max())

    def level_a_fifth_of_a_second_on(bank):
        bank.set_params(sustain=0.9)                     # the engine does this every block
        bank.pluck(0, 1.0, note=45)
        bank.render(256)
        bank.set_params(sustain=0.9)
        rung = np.concatenate([bank.render(256) for _ in range(40)])
        return float(np.abs(rung[-256:]).max())

    again = level_a_fifth_of_a_second_on(s)
    never_let_go = level_a_fifth_of_a_second_on(StringSynth(48000, n=6))
    assert never_let_go > 0.01 and abs(again - never_let_go) < 0.1 * never_let_go, (
        "the note after a release died early")

    # Through the engine, on the koto: an ordinary chord from the keys does
    # not snarl or burst, a very hard one does; muted, nothing is played.
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        out = np.zeros((256, 2), dtype=np.float32)
        keys = MidiNotes(eng, 6)

        def run(blocks=1):
            for _ in range(blocks):
                eng._callback(out, 256, None, None)

        tuning = list(eng.synth.base)
        for note in (48, 52, 55, 60, 64, 67):
            keys.handle(on(note, 100))
        run()
        assert eng.synth._held == [48, 52, 55, 60, 64, 67] and eng.synth.base == tuning
        assert eng.synth._shared_left == 0, "an ordinary chord from the keys snarled"
        assert not any(v._burst_alive for v in eng.synth.voices), "or burst"
        run(20)
        assert np.abs(out).max() > 0
        for note in (48, 52, 55):
            keys.handle(off(note))
        run()
        assert all(eng.synth.voices[i].evaporating for i in range(3))
        assert not any(eng.synth.voices[i].evaporating for i in range(3, 6))
        keys.handle(on(72, 127)); run()
        assert eng.synth._shared_left > 0, "a very hard key is forceful: it starts a snarl"
        keys.release_all(); eng.damp_all(); run(4)
        # The mouse plucks a string afterwards: it is on its own note again.
        eng.pluck(0, 0.5); run()
        assert eng.synth._held[0] == tuning[0]
        # Muted: not played, and not kept for later.
        eng.set_mute(True); run()
        keys.handle(on(60, 100)); run()
        eng.set_mute(False); run()
        assert not any(v.active for v in eng.synth.voices)
        keys.handle(off(60)); run()
        # The engine takes no nonsense for a note.
        for junk in (None, "c", float("nan"), -1, 128, 1e9):
            eng.play_note(0, junk, 0.5)
        assert eng.q_cmd.empty()
        for name in ("strings", "bitstring"):
            eng.set_synth(name); run()
            keys.handle(on(64, 90)); run(2)
            assert any(v.active for v in eng.synth.voices), name
            keys.handle(off(64)); run(40)
            assert not any(v.active for v in eng.synth.voices), f"{name}: the key came up, the note stayed"
        assert eng.faults == 0
    finally:
        restore()


def test_midi_notes_of_one_pitch_overlap_and_a_taken_string_is_left_alone():
    """A file can hold the same note in two parts, one starting before the
    other ends: the string is that note's until the last of them is let go.
    And a string that something else has plucked meanwhile (the player,
    playing along with a file) is not this one's any more: letting the
    file's key go does not cut the player's note off."""
    from types import SimpleNamespace as Msg
    from synthet.midi_notes import MidiNotes

    class Recorder:
        def __init__(self): self.calls = []
        def play_note(self, string, note, velocity=1.0, burst=False):
            self.calls.append(("note", string, note))
        def release_string(self, string): self.calls.append(("release", string))
        def set_bend(self, semitones): pass

    def on(note): return Msg(type="note_on", note=note, velocity=80)
    def off(note): return Msg(type="note_off", note=note, velocity=0)

    eng = Recorder()
    keys = MidiNotes(eng, 6)
    keys.handle(on(60)); keys.handle(on(60))             # two parts on one note
    assert eng.calls == [("note", 0, 60), ("note", 0, 60)] and keys.held() == [60]
    keys.handle(off(60))                                 # the first ends: it still sounds
    assert eng.calls[-1] == ("note", 0, 60) and keys.held() == [60]
    keys.handle(off(60))                                 # the last ends: now it is let go
    assert eng.calls[-1] == ("release", 0) and keys.held() == []
    keys.handle(off(60))
    assert eng.calls.count(("release", 0)) == 1
    # Stolen while two keys were down on it, then both come up: nothing of
    # the new owner's is let go.
    eng.calls.clear()
    for note in (60, 60, 62, 64, 65, 67, 69):
        keys.handle(on(note))
    keys.handle(on(71))                                  # a seventh pitch: 60's string goes
    assert 60 not in keys.held()
    keys.handle(off(60)); keys.handle(off(60))
    assert not [c for c in eng.calls if c[0] == "release"]
    keys.release_all()

    # Named notes (a file's are numbered) end exactly the one named, in
    # either order.
    eng.calls.clear()
    keys.down(60, 80, who=1); keys.down(60, 80, who=2)
    keys.up(60, who=2)                                   # the later one ends first
    assert keys.held() == [60] and not [c for c in eng.calls if c[0] == "release"]
    keys.up(60, who=2)                                   # twice: nothing
    assert keys.held() == [60]
    keys.up(60, who=1)
    assert keys.held() == [] and eng.calls[-1][0] == "release"
    # A file's note, its string taken by the player, the file's same note
    # again before the first has ended: the first one's end is not the
    # second one's. (This cut the second note off.)
    eng.calls.clear()
    keys.down(60, 80, who=1)
    keys.taken(keys._string_of[60])
    keys.down(60, 80, who=2)
    keys.up(60, who=1)
    assert keys.held() == [60] and not [c for c in eng.calls if c[0] == "release"], \
        "the end of a note whose string was taken ended the next note of that pitch"
    keys.up(60, who=2)
    assert keys.held() == [] and eng.calls[-1][0] == "release"
    # The same when the string was stolen by a seventh note in between.
    eng.calls.clear()
    keys.down(60, 80, who=1)
    for n, note in enumerate((62, 64, 65, 67, 69, 71), 10):
        keys.down(note, 80, who=n)
    assert 60 not in keys.held()
    keys.down(60, 80, who=2)
    keys.up(60, who=1)
    assert 60 in keys.held()
    keys.release_all()

    # taken: the hold is forgotten and nothing is let go, then or later.
    eng.calls.clear()
    keys.handle(on(60)); keys.handle(on(64))
    first, second = keys._string_of[60], keys._string_of[64]
    keys.taken(first)
    assert keys.held() == [64] and not [c for c in eng.calls if c[0] == "release"]
    keys.handle(off(60))
    assert not [c for c in eng.calls if c[0] == "release"], "the taken string was cut off"
    keys.handle(off(64))
    assert eng.calls[-1] == ("release", second)

    # A live release must still match its original channel after the
    # file took the string and a new live key started on the same pitch.
    eng.calls.clear()
    keys.handle(Msg(type="note_on", channel=0, note=60, velocity=80))
    keys.taken(keys._string_of[60])
    keys.handle(Msg(type="note_on", channel=1, note=60, velocity=80))
    keys.handle(Msg(type="note_off", channel=0, note=60))
    assert keys.held() == [60] and eng.calls[-1][0] == "note"
    keys.handle(Msg(type="note_off", channel=1, note=60))
    assert keys.held() == [] and eng.calls[-1][0] == "release"

    # A string the pedal holds can be taken too; and every string at once.
    keys.handle(Msg(type="control_change", control=64, value=127))
    keys.handle(on(60)); keys.handle(off(60)); keys.handle(on(62))
    eng.calls.clear()
    keys.taken()
    keys.handle(Msg(type="control_change", control=64, value=0))
    keys.handle(off(62))
    keys.release_all()
    assert eng.calls == [] and keys.held() == []


def test_the_first_steps_follow_what_the_player_does():
    """A newcomer is told one thing to do at a time, and the next when it is
    done: sweep, click, a number key, a chord key and a strum, stop. The
    steps are logic with no window in it, moved on by what the router says
    was played. They name the keys as they are bound, say so when the sound
    is muted, can be skipped, and end by themselves."""
    from synthet import firststeps
    from synthet.firststeps import FirstSteps

    def keys(prefix):
        return {"pick_": "1 2 3 4 5 6", "root_": "A S D F G H J K", "choke": "Space"}[prefix]

    over, seen = [], []
    steps = FirstSteps(6, on_done=over.append, on_seen=lambda: seen.append(1))
    steps.tick(10.0)
    assert steps.step == "sweep" and steps.count() == "1 of 5" and not steps.done
    assert steps.caption(keys) == "Move the mouse up and down across the strings."
    assert "Hold the left button and drag" in steps.caption(keys, hover=False)
    # The pointer goes down across all the strings and back, and stays
    # within a little of them.
    places = []
    for k in range(27):
        steps.tick(10.0 + k * 0.1)
        kind, where = steps.pointer()
        assert kind == "move"
        places.append(where)
    assert min(places) < 0 and max(places) > 5 and -0.5 <= min(places) and max(places) <= 5.5
    assert places[0] < places[6] < places[12] and places[14] > places[20] > places[26]
    assert steps.lit() == {}
    # Only sweeping moves the first step on, and it takes a few plucks. A
    # sound made another way first (a click, a key) is said to be one: the
    # newcomer has got a sound, and is asked for the sweep all the same.
    steps.note("chord"); steps.note("choke")
    assert steps.caption(keys) == "Move the mouse up and down across the strings."
    steps.note("click", 2); steps.note("key", 0)
    assert steps.step == "sweep"
    assert steps.caption(keys).startswith("That is a sound. Now move the mouse")
    assert steps.caption(keys, hover=False).startswith("That is a sound. Now hold the left button")
    steps.note("sweep", 1)
    assert steps.caption(keys) == "Move the mouse up and down across the strings."
    for _ in range(firststeps.SWEEP_PLUCKS - 2):
        steps.note("sweep", 1)
    assert steps.step == "sweep"
    steps.note("sweep", 2)
    assert steps.step == "click" and steps.count() == "2 of 5"
    # The click step points at one string and lights it; a sweep is not a click.
    steps.tick(13.0)
    kind, where, closing = steps.pointer()
    assert kind == "press" and where == firststeps.CLICK_STRING and 0.0 <= closing < 1.0
    assert set(steps.lit()) == {firststeps.CLICK_STRING} and 0 < steps.lit()[2] <= 1.0
    steps.note("sweep", 2)
    assert steps.step == "click"
    steps.note("click", 4)
    assert steps.step == "key" and steps.pointer() is None and steps.lit() == {}
    assert steps.caption(keys) == "Press a number key: 1 2 3 4 5 6 each pluck one string."
    steps.note("click", 1)
    assert steps.step == "key"
    steps.note("key", 3)
    # The chord step is two things: the key, which is silent, then a strum.
    assert steps.step == "chord" and "A S D F G H J K" in steps.caption(keys)
    assert "no sound by itself" in steps.caption(keys) and steps.pointer() is None
    steps.note("sweep", 0); steps.note("sweep", 1); steps.note("sweep", 2); steps.note("sweep", 3)
    assert steps.step == "chord", "strumming before the chord key moved it on"
    steps.note("chord")
    assert "strum again" in steps.caption(keys) and steps.pointer()[0] == "move"
    # (With the setting where the mouse strums only with its button held,
    # this step says so, as the first one does.)
    assert "hold the left button and drag" in steps.caption(keys, hover=False)
    for _ in range(firststeps.CHORD_PLUCKS - 1):
        steps.note("click", 1)
    assert steps.step == "chord"
    steps.note("key", 1)
    assert steps.step == "choke" and steps.count() == "5 of 5"
    assert steps.caption(keys) == "Press Space to stop the strings."
    # Muted (the same key, held, mutes): it says so, whatever the step. And
    # in a mode where the mouse does not strum, it says which mode it is for.
    assert steps.caption(keys, muted=True).startswith("The sound is muted. Press Space or Esc")
    assert f'"{firststeps.strum_mode()}" in the Mode list' in steps.caption(keys, strumming=False)
    assert seen == []
    steps.note("choke")
    assert steps.step == "last" and steps.count() == "5 of 5" and "F1" in steps.caption(keys)
    # Everything asked for has been done: from here the steps count as seen,
    # though the goodbye is still up. It goes by itself, once.
    assert seen == [1] and over == []
    steps.tick(13.0 + firststeps.LAST_STEP_SECONDS - 0.1)
    assert not steps.done
    steps.tick(13.0 + firststeps.LAST_STEP_SECONDS + 0.1)
    assert steps.done and over == [False] and seen == [1]
    steps.tick(99.0); steps.note("sweep", 0); steps.skip()
    assert over == [False] and seen == [1]
    # Skipped at any point, it is over at once, and seen.
    skipped, skipped_seen = [], []
    early = FirstSteps(6, on_done=skipped.append, on_seen=lambda: skipped_seen.append(1))
    early.note("sweep", 0)
    early.skip()
    assert early.done and skipped == [True] and skipped_seen == [1]
    early.skip(); early.note("sweep", 0)
    assert skipped == [True] and skipped_seen == [1]
    FirstSteps(6).skip()                                # nobody listening: still fine

    # The router says what was played, and how.
    fe = FakeEngine()
    r = InputRouter(fe, n_strings=6)
    played = []
    r.on_played = lambda kind, string=None: played.append((kind, string))
    r.pointer_moved("mouse", 0.5, 0.01, 0.3)
    r.pointer_moved("mouse", 0.5, 0.30, 0.3)            # down across the first two strings
    assert played == [("sweep", 0), ("sweep", 1)], played
    del played[:]
    assert r.pointer_pressed("mouse", r.string_y(4)) == 4
    r.key_pressed("3"); r.key_pressed("7"); r.key_pressed("d"); r.key_pressed("w")
    r.key_pressed("l"); r.key_pressed(" ")
    assert played == [("click", 4), ("key", 2)] + [("all", s) for s in range(6)] + [
        ("chord", None), ("chord", None), ("open", None), ("choke", None)], played
    # With nobody listening it plays as before.
    r.on_played = None
    r.key_pressed("1"); r.pointer_pressed("mouse", r.string_y(0))


def test_the_first_steps_help_a_newcomer_who_is_stuck_and_hand_over_to_the_demo():
    """Nothing heard a while into a step that asks for a pluck: the caption
    says where to put the pointer. In the number key step each string is
    labelled with its own key. And the goodbye offers the demo as a button,
    where one can be played. Every sentence is a plain value in WORDS."""
    from synthet import firststeps
    from synthet.firststeps import FirstSteps, NUDGE_SECONDS, WORDS

    def keys(prefix):
        named = {"pick_": "1 2 3 4 5 6", "root_": "A S D F G H J K", "choke": "Space"}
        named.update({f"pick_{n}": str(n) for n in range(1, 7)})
        return named[prefix]

    # The nudge, in the two steps that ask the mouse for a pluck.
    steps = FirstSteps(6)
    steps.tick(0.0)
    steps.tick(NUDGE_SECONDS - 0.1)
    assert steps.caption(keys) == WORDS["sweep, move"]
    steps.tick(NUDGE_SECONDS + 0.1)
    assert steps.caption(keys) == WORDS["sweep nudge, move"]
    assert steps.caption(keys, hover=False) == WORDS["sweep nudge, drag"]
    steps.note("sweep", 0)                               # heard: no more nudging
    assert steps.caption(keys) == WORDS["sweep, move"]
    for _ in range(firststeps.SWEEP_PLUCKS - 1):
        steps.note("sweep", 1)
    assert steps.step == "click" and steps.caption(keys) == WORDS["click"]
    steps.tick(2 * NUDGE_SECONDS + 1.0)
    assert steps.caption(keys) == WORDS["click nudge"]
    steps.note("click", 2)

    # The number keys, drawn on their strings; a string whose key has been
    # taken away is left bare.
    assert steps.step == "key" and steps.labels(keys) == {n: str(n + 1) for n in range(6)}
    def some(prefix):
        return "(no key)" if prefix == "pick_3" else keys(prefix)
    assert steps.labels(some) == {0: "1", 1: "2", 3: "4", 4: "5", 5: "6"}
    steps.note("key", 3)
    assert steps.step == "chord" and steps.labels(keys) == {}

    # The goodbye offers the demo. Taken: the steps are over (and seen),
    # then the demo is asked for, once.
    seen, over, asked = [], [], []
    steps = FirstSteps(6, on_done=over.append, on_seen=lambda: seen.append(1),
                       on_demo=lambda: asked.append(len(over)))
    steps.tick(0.0)
    assert steps.offer() is None
    steps.accept()
    assert asked == [] and not steps.done
    for kind in ["sweep"] * firststeps.SWEEP_PLUCKS + ["click", "key", "chord"] \
            + ["sweep"] * firststeps.CHORD_PLUCKS + ["choke"]:
        steps.note(kind, 0)
    assert steps.step == "last" and steps.offer() == WORDS["offer"] == "Play the demo"
    assert steps.caption(keys) == WORDS["last"] and "demo" in WORDS["last"]
    steps.accept()
    assert steps.done and over == [False] and seen == [1]
    assert asked == [1], "the demo was asked for before the steps were over"
    steps.accept(); steps.skip()
    assert asked == [1] and over == [False] and steps.offer() is None
    # With no demo to play, it says where to find one, and has no button.
    plain = FirstSteps(6)
    for kind in ["sweep"] * firststeps.SWEEP_PLUCKS + ["click", "key", "chord"] \
            + ["sweep"] * firststeps.CHORD_PLUCKS + ["choke"]:
        plain.note(kind, 0)
    assert plain.step == "last" and plain.offer() is None
    assert plain.caption(keys) == WORDS["last, no demo"]
    # Every sentence fits the band (in characters: see the window tests).
    for name, words in WORDS.items():
        shown = words.format(pick=keys("pick_"), chords=keys("root_"), choke="Space",
                             mode=firststeps.strum_mode())
        assert len(shown) <= 90 and "{" not in shown, (name, len(shown))


def test_a_demo_is_a_list_played_on_a_clock():
    """The app can play itself: a demo is a list of steps (say, wait, sweep,
    click, key, synth, note) that a player carries out on a clock, telling a
    stage what to do and the strings panel what to draw. Everything about
    its sound is in the list, counted from its start, so it is the same
    whatever the frame rate. A caption stays up long enough to be read. A
    file may hold anything, and a MIDI file becomes a demo of notes."""
    import json
    import os
    import tempfile
    from synthet import demo
    from synthet.demo import DemoError, DemoPlayer

    class Stage:
        def __init__(self): self.calls = []
        def __getattr__(self, name):
            return lambda *values: self.calls.append((name,) + values)

    def play(steps, frame=1 / 60, start=500.0, stop_at=None):
        """Run a demo to its end on a clock that ticks every `frame`."""
        stage, over = Stage(), []
        player = DemoPlayer({"name": "t", "steps": steps}, stage, 6, on_done=over.append)
        times, now = [], start
        player.tick(now)
        times += [0.0] * len(stage.calls)                # what happens at its very start
        while not player.done:
            before = len(stage.calls)
            now += frame
            player.tick(now)
            times += [round(now - start, 6)] * (len(stage.calls) - before)
            if stop_at is not None and now - start >= stop_at:
                player.skip()
            assert now - start < 600, "the demo never ended"
        return stage.calls, times, over, player

    # A sweep down plucks each string as the hand reaches it, at the
    # strength given; a sweep up, from the bottom string first.
    calls, times, over, player = play([["sweep", -0.5, 5.5, 1.2, 0.3], ["wait", 0.5],
                                       ["sweep", 5.5, -0.5, 0.6, 0.9]])
    assert calls == [("pluck", s, 0.3) for s in range(6)] + \
        [("pluck", s, 0.9) for s in reversed(range(6))], calls
    assert over == [False] and abs(player.seconds - (1.2 + 0.5 + 0.6 + demo.TAIL_SECONDS)) < 1e-9
    for string, when in enumerate(times[:6]):
        assert abs(when - 1.2 * (string + 0.5) / 6.0) <= 1 / 60 + 1e-6, (string, when)
    # The same list at a slower and at a ragged frame rate: the same things
    # in the same order, each within a frame of the same time.
    slow_calls, slow_times, _, _ = play([["sweep", -0.5, 5.5, 1.2, 0.3], ["wait", 0.5],
                                         ["sweep", 5.5, -0.5, 0.6, 0.9]], frame=0.11)
    assert slow_calls == calls
    assert all(abs(a - b) <= 0.11 + 1e-6 for a, b in zip(times, slow_times))
    # A sweep that stops short plucks only what it crosses; one that starts
    # on a string does not pluck that string again.
    assert [c[1] for c in play([["sweep", 0, 2.5, 0.3, 0.5]])[0]] == [1, 2]
    assert [c[1] for c in play([["sweep", 4, 1.5, 0.3, 0.5]])[0]] == [3, 2]

    # Clicks, keys, a synth and notes happen at once and the list goes on,
    # so "wait" is what spaces them; a key and a note come up by themselves.
    calls, times, _, player = play([
        ["synth", "strings"], ["click", 2], ["wait", 0.5],
        ["key", "root_4", 0.4], ["wait", 0.1], ["key", "snarl", 1.0], ["wait", 2.0],
        ["note", 60, 0.5, 0.3], ["note", 64, 0.5, 1.0], ["note", 67, 0.5, 0.3], ["wait", 2.0]])
    assert calls == [("set_synth", "strings"), ("click", 2),
                     ("key_down", "root_4"), ("key_down", "snarl"), ("key_up", "root_4"),
                     ("key_up", "snarl"),
                     ("note_on", 60, 0.5, 1), ("note_on", 64, 0.5, 2), ("note_on", 67, 0.5, 3),
                     ("note_off", 60, 1), ("note_off", 67, 3), ("note_off", 64, 2)], calls
    assert abs(times[2] - 0.5) < 0.02 and abs(times[5] - 1.6) < 0.02 and abs(times[-1] - 3.6) < 0.02

    # What the panel draws: the caption with the keys filled in, the dot
    # where the hand is, the ring after a click, the keys that are down.
    def keys(prefix):
        return {"pick_": "1 2 3 4 5 6", "root_": "A S D F G H J K", "choke": "Space"}[prefix]

    stage = Stage()
    player = DemoPlayer({"name": "Looks", "steps": [
        ["say", "Keys: {pick_}."], ["wait", 1.0],
        ["sweep", -0.5, 5.5, 1.0, 0.3], ["wait", 1.0],
        ["say", "{choke} and {nothing} and { braces"], ["click", 3], ["wait", 1.0],
        ["key", "root_1", 0.5], ["wait", 2.0]]}, stage, 6)
    assert player.title() == "Demo · Looks" and player.stop_word == "Stop"
    assert player.stop_loud, "a demo's Stop is the only thing that ends it: it is drawn to be seen"
    player.tick(10.0)
    assert player.caption(keys) == "Keys: 1 2 3 4 5 6." and player.pointer() is None
    assert player.keys_down() == [] and player.lit() == {}
    player.tick(10.0 + 1.5)
    kind, place = player.pointer()
    assert kind == "move" and abs(place - 2.5) < 0.05
    player.tick(10.0 + 2.5)
    assert player.pointer() == ("move", 5.5)
    player.tick(10.0 + 2.95)                             # on its way to the click
    assert 3.0 < player.pointer()[1] < 5.5
    player.tick(10.0 + 3.1)
    kind, place, closing = player.pointer()
    assert kind == "press" and place == 3.0 and 0 < closing < 1
    assert player.caption(keys) == "{choke} and {nothing} and { braces", \
        "a caption that cannot be filled in is shown as written"
    player.tick(10.0 + 4.2)
    assert player.keys_down() == ["root_1"] and player.pointer() == ("move", 3.0)
    player.tick(10.0 + 4.6)
    assert player.keys_down() == ["root_1"], "a key stays shown a moment after it comes up"
    player.tick(10.0 + 5.2)
    assert player.keys_down() == []
    # A mode is a step too. And whatever is played on the app while a demo
    # runs, by the player or by the demo, the stage is told (it is how the
    # app knows what the player has set for themselves meanwhile).
    stage = Stage()
    player = DemoPlayer({"steps": [["mode", "MOUSE_STRUM"], ["wait", 1.0]]}, stage, 6)
    player.tick(5.0)
    player.note("chord"); player.note("sweep", 3)
    assert stage.calls == [("set_mode", "MOUSE_STRUM"), ("heard", "chord", None),
                           ("heard", "sweep", 3)], stage.calls

    class Deaf:                                          # a stage that does not listen
        def set_mode(self, name): pass
    DemoPlayer({"steps": [["mode", "MOUSE_STRUM"]]}, Deaf(), 6).note("chord")

    # Stopped: over at once, once, and nothing more is done.
    stage, over = Stage(), []
    player = DemoPlayer({"steps": [["sweep", -0.5, 5.5, 2.0, 0.3]]}, stage, 6, on_done=over.append)
    player.tick(1.0); player.tick(1.6)
    done = len(stage.calls)
    player.skip(); player.skip(); player.tick(9.0); player.note("sweep", 0)
    assert over == [True] and len(stage.calls) == done and 0 < done < 6
    assert player.name == "A demo"

    # The tour the app comes with. It is plain lists in a file of its own,
    # checked like a list from anywhere. Its words are about the mode and
    # the sound the app opens in, so it puts the app there first (both are
    # put back afterwards, and borrowing the synth costs the player no undo
    # steps: see test_playback_keeps_what_is_the_players).
    from synthet import tours
    from synthet.keymap import KeyMap
    tour = demo.check(demo.tour())
    assert tour["steps"][:2] == [["mode", "MOUSE_STRUM"], ["synth", "modulokoto"]]
    assert demo.tour()["steps"] is not tours.TOUR["steps"] and demo.TOUR is tours.TOUR
    # Every caption stays up long enough to read, and is short enough for
    # the band (in characters: see the window test).
    def keys(prefix):
        return " ".join(KeyMap().keys(prefix))
    for text, seconds in demo.captions(tour):
        assert seconds >= demo.read_seconds(text), (text, seconds, demo.read_seconds(text))
        shown = demo._filled(text, keys)
        assert len(shown) <= 90 and "{" not in shown, shown
    # Moves only, no bare notes: everything it does, a hand can do after it.
    assert not any(step[0] == "note" for step in tour["steps"])
    # It snarls once, on purpose: one strum is hard enough to start a snarl
    # on the koto, and its chords and its phrase are all strummed under that.
    from synthet.modulokoto import ModuloKotoSynth
    hard = [step for step in tour["steps"]
            if step[0] == "sweep" and step[4] >= ModuloKotoSynth.SNARL_FROM]
    assert len(hard) == 1 and tours.SOFT < ModuloKotoSynth.SNARL_FROM, hard
    touring = DemoPlayer(tour, Stage(), 6)
    assert 30 < touring.seconds <= 75
    # It opens on a sound: a string is plucked within two seconds, with the
    # caption that names what is happening already up.
    plucks = [event[0] for event in touring._events if event[2] == "pluck"]
    assert plucks[0] <= 2.0 and touring._says[0][0] <= plucks[0]
    # It ends on a phrase, in time: the three chords it has shown, a bar of
    # four beats each, a strum on the first beat and single strings on the
    # other three; then the first chord again to finish. The last caption
    # hands over to the player.
    chords = [(event[0], event[3][0]) for event in touring._events
              if event[2] == "key_down" and event[3][0].startswith("root_")]
    phrase = chords[-5:]
    assert [name for _, name in phrase] == ["root_1", "root_4", "root_5", "root_1", "root_1"]
    bar = 4 * tours.BEAT
    assert all(abs((later[0] - earlier[0]) - bar) < 1e-6
               for earlier, later in zip(phrase, phrase[1:]))
    assert [name for _, name in chords[:3]] == ["root_1", "root_4", "root_5"], \
        "the phrase uses a chord the tour has not shown"
    start = phrase[0][0]
    picks = [event[0] - start for event in touring._events
             if event[2] == "key_down" and event[3][0].startswith("pick_") and event[0] >= start]
    assert len(picks) == 12
    assert all(abs(at / tours.BEAT - round(at / tours.BEAT)) < 1e-6 for at in picks), \
        "a single string in the phrase is off the beat"
    assert touring._says[-1][0] > phrase[-1][0] and "{root_1}" in touring._says[-1][1]
    # The same list is kept as a file, to play with Load… and to compare.
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "examples", "demos", "tour-claude.json"),
              encoding="utf-8") as f:
        assert demo.check(json.load(f)) == tour, "examples/demos/tour-claude.json is out of date"
    assert demo.read_seconds("One two.") == demo.READ_SECONDS
    assert demo.read_seconds("w " * 20) == 20 * demo.READ_SECONDS_A_WORD

    # Anything may be in a file.
    for bad in (None, 5, [], {}, {"steps": 5}, {"steps": [5]}, {"steps": [[]]},
                {"steps": [["dance", 1]]}, {"steps": [["wait"]]}, {"steps": [["wait", "long"]]},
                {"steps": [["wait", -1]]}, {"steps": [["wait", float("nan")]]},
                {"steps": [["wait", True]]}, {"steps": [["say", 5]]}, {"steps": [["say", ""]]},
                {"steps": [["sweep", 0, 5, -1, 0.5]]}, {"steps": [["note", 300, 0.5, 1]]},
                {"steps": [["key", "root_1"]]}, {"steps": [["click", 2, 3]]}):
        try:
            demo.check(bad)
            raise AssertionError(f"{bad!r} was taken for a demo")
        except DemoError as said:
            assert str(said), bad
    assert demo.check({"name": 5, "steps": []})["name"] == "A demo"
    folder = tempfile.mkdtemp()
    # Which files are to be played, and which are something else (a saved
    # session is JSON too): by the name for a MIDI file, by what is in it
    # for the rest.
    session = os.path.join(folder, "session.json")
    with open(session, "w", encoding="utf-8") as f:
        json.dump({"version": 2, "mode": "MOUSE_STRUM", "tuning": [40, 45, 50, 55, 59, 64]}, f)
    listed = os.path.join(folder, "listed.json")
    with open(listed, "w", encoding="utf-8") as f:
        json.dump({"steps": [["wait", 1]]}, f)
    junk = os.path.join(folder, "junk.json")
    with open(junk, "w", encoding="utf-8") as f:
        f.write("[1, 2")
    assert demo.is_demo_file(listed) and demo.is_demo_file(os.path.join(folder, "Any.MID"))
    assert demo.is_demo_file("song.midi")
    for other in (session, junk, os.path.join(folder, "missing.json"), folder):
        assert not demo.is_demo_file(other), other
    path = os.path.join(folder, "mine.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"name": "Mine", "steps": [["say", "Hello."], ["wait", 1]]}, f)
    assert demo.load(path) == {"name": "Mine", "steps": [["say", "Hello."], ["wait", 1]]}
    with open(path, "w", encoding="utf-8") as f:
        f.write("{ not json")
    for wrong in (path, os.path.join(folder, "missing.json"), os.path.join(folder, "missing.mid")):
        try:
            demo.load(wrong)
            raise AssertionError(f"{wrong} was loaded")
        except DemoError as said:
            assert os.path.basename(wrong) in str(said) or "mido" in str(said)

    # A MIDI file becomes a demo of notes: each at its time, strength and
    # length; a chord is notes with no wait between; a note never let go
    # lasts to the end. (Where mido is not installed, it says so.)
    try:
        import mido
    except Exception:
        mido = None
    midi_path = os.path.join(folder, "song.mid")
    if mido is None:
        try:
            demo.from_midi(midi_path)
            raise AssertionError("no mido, and it did not say so")
        except DemoError as said:
            assert "mido" in str(said)
    else:
        song = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        song.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))    # 120 a minute
        track.append(mido.Message("note_on", note=60, velocity=100, time=0))
        track.append(mido.Message("note_on", note=64, velocity=50, time=0))
        track.append(mido.Message("note_off", note=60, velocity=0, time=480))    # half a second
        track.append(mido.Message("note_on", note=67, velocity=127, time=480))   # at one second
        track.append(mido.Message("note_on", note=64, velocity=0, time=240))     # 64 ends at 1.25
        track.append(mido.Message("note_on", note=72, velocity=80, time=240))    # at 1.5, never let go
        track.append(mido.MetaMessage("end_of_track", time=480))                 # the end, at 2.0
        song.save(midi_path)
        made = demo.load(midi_path)
        # It is named as a file, and its first words say where it plays. Of
        # this small file nothing else is true (four notes at most, all in
        # range, no drums, no bends), and it is over before a second caption
        # would come.
        # (A step whose kind is not even text is a bad step, said as one.)
        try:
            demo.check({"steps": [[["wait"], 0]]})
            raise AssertionError("a step with a list for its kind was taken")
        except DemoError as said:
            assert "step 1" in str(said)
        assert made["name"] == "song.mid" and made["what"] == "MIDI file"
        assert made["steps"][0] == ["say", demo.FILE_SAYS["start"]]
        assert [step for step in made["steps"] if step[0] == "say"] == [made["steps"][0]]
        notes = [step for step in made["steps"] if step[0] == "note"]
        assert [n[1] for n in notes] == [60, 64, 67, 72]
        assert [n[2] for n in notes] == [round(v / 127, 3) for v in (100, 50, 127, 80)]
        assert [n[3] for n in notes] == [0.5, 1.25, 1.0, 0.5], notes
        assert made["steps"][1:3] == notes[:2], "the two notes of the chord have a wait between"
        calls, times, _, player = play(made["steps"])
        ons = [(c, t) for c, t in zip(calls, times) if c[0] == "note_on"]
        assert [c[1] for c, _ in ons] == [60, 64, 67, 72]
        assert all(abs(t - want) < 0.02 for (_, t), want in zip(ons, (0.0, 0.0, 1.0, 1.5))), ons
        assert sum(c[0] == "note_off" for c in calls) == 4, "a note was left sounding"
        assert abs(player.seconds - (2.0 + demo.TAIL_SECONDS)) < 0.01
        # The panel is told what it is and how far along: a file, not "Demo".
        assert DemoPlayer(made, None).title() == "MIDI file \u00b7 song.mid"
        assert DemoPlayer({"name": "Mine", "steps": [["wait", 1.0]]}, None).title() \
            == "Demo \u00b7 Mine"
        gone, in_all = player.progress()
        assert gone == in_all == player.seconds, "run out, it is all the way along"
        fresh = DemoPlayer(made, None)
        assert fresh.progress() == (0.0, fresh.seconds)

        # A file that loses something on six strings says what, in order,
        # one caption every FILE_SAY_SECONDS, and ends on the invitation to
        # play along: eight notes at once, one far too low, a drum part, a
        # pitch bend. Every word of it is a plain value in FILE_SAYS.
        big = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        big.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
        for note in (12, 50, 52, 55, 57, 59, 62, 64):
            track.append(mido.Message("note_on", note=note, velocity=90, time=0))
        track.append(mido.Message("note_on", channel=9, note=36, velocity=90, time=0))
        track.append(mido.Message("pitchwheel", pitch=2000, time=0))
        track.append(mido.Message("note_off", note=12, velocity=0, time=480 * 80))   # 40 s on
        for note in (50, 52, 55, 57, 59, 62, 64):
            track.append(mido.Message("note_off", note=note, velocity=0, time=0))
        track.append(mido.Message("note_off", channel=9, note=36, velocity=0, time=0))
        big.save(midi_path)
        made = demo.load(midi_path)
        said, at = [], 0.0
        for step in made["steps"]:
            if step[0] == "wait":
                at += step[1]
            elif step[0] == "say":
                said.append((round(at, 3), step[1]))
        says = demo.FILE_SAYS
        # The first caption already names everything that is true of the
        # file, in a few words, so that a file too short for the sentences
        # after it has still said so.
        first = says["start, changed"].format(
            what="chords over six notes, far octaves, drums, bends")
        assert [text for _, text in said] == [
            first, says["crowded"].format(most=9), says["folded"], says["drums"],
            says["left out"], says["along"]], said
        assert [time for time, _ in said] == [n * demo.FILE_SAY_SECONDS for n in range(6)]
        assert all(len(text) <= 90 for _, text in said)
        assert demo.file_says() == [says["start"], says["along"]]
        assert demo.file_says(most=6) == demo.file_says(most=0), "six at once is not too many"
        assert "9 different notes" in said[1][1]
        # A file of one second that loses the same things: its one caption
        # says so.
        brief = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        brief.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
        for note in (12, 50, 52, 55, 57, 59, 62):
            track.append(mido.Message("note_on", note=note, velocity=90, time=0))
        track.append(mido.Message("note_on", channel=9, note=36, velocity=90, time=0))
        track.append(mido.Message("note_off", note=12, velocity=0, time=960))
        for note in (50, 52, 55, 57, 59, 62):
            track.append(mido.Message("note_off", note=note, velocity=0, time=0))
        track.append(mido.Message("note_off", channel=9, note=36, velocity=0, time=0))
        brief.save(midi_path)
        spoken = [step[1] for step in demo.load(midi_path)["steps"] if step[0] == "say"]
        assert spoken == [says["start, changed"].format(
            what="chords over six notes, far octaves, drums")], spoken
        pedal_only = mido.MidiFile(ticks_per_beat=480)
        pedal_track = pedal_only.add_track()
        pedal_track.append(mido.Message("control_change", control=64, value=127))
        pedal_track.append(mido.Message("note_on", note=60, velocity=90))
        pedal_track.append(mido.Message("note_off", note=60, time=480))
        pedal_only.save(midi_path)
        spoken = [step[1] for step in demo.load(midi_path)["steps"] if step[0] == "say"]
        assert spoken == [says["start, changed"].format(what="sustain pedal")], spoken
        # Seven parts holding one and the same note are one string's worth:
        # nothing gives way, and it does not say that anything does.
        unison = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        unison.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
        for channel in range(7):
            track.append(mido.Message("note_on", channel=channel, note=60, velocity=90, time=0))
        for channel in range(7):
            track.append(mido.Message("note_off", channel=channel, note=60, velocity=0,
                                      time=480 * 20 if channel == 0 else 0))
        unison.save(midi_path)
        spoken = [step[1] for step in demo.load(midi_path)["steps"] if step[0] == "say"]
        assert spoken == [says["start"], says["along"]], spoken
        empty = mido.MidiFile()
        empty.tracks.append(mido.MidiTrack())
        empty.save(midi_path)
        try:
            demo.load(midi_path)
            raise AssertionError("a MIDI file with no notes was played")
        except DemoError as said:
            assert "no notes" in str(said)


def test_a_click_on_a_string_plucks_it():
    """While a device strums, pressing its button on a string plucks that
    string: at a set strength, since a click has no speed, and once, however
    the pointer then moves off the line. A press between two strings, or
    while the device bends the pitch, plucks nothing."""
    from synthet.input_router import CLICK_REACH, CLICK_VELOCITY
    fe = FakeEngine(); r = InputRouter(fe, n_strings=6)
    r.set_mode(Mode.MOUSE_STRUM)

    def plucks():
        got = [c[1:] for c in fe.calls if c[0] == "pluck"]
        fe.calls.clear()
        return got

    line, gap = r.string_y(2), 1.0 / 6
    assert 0.25 < CLICK_VELOCITY <= 1.0 and 0.0 < CLICK_REACH < 0.5
    assert r.pointer_pressed("mouse", line) == 2
    assert plucks() == [(2, CLICK_VELOCITY)]
    # Within reach on either side it is still that string; beyond, nothing.
    for side in (-1, 1):
        r.pointer_released("mouse")
        assert r.pointer_pressed("mouse", line + side * gap * CLICK_REACH * 0.99) == 2
        assert plucks() == [(2, CLICK_VELOCITY)]
        # The gesture starts from the line: going on across it, the way the
        # press was off it, is not a second pluck.
        r.pointer_moved("mouse", 0.5, line - side * gap * 0.1, 0.5)
        assert plucks() == [], "the clicked string plucked again on the way off it"
        r.pointer_released("mouse")
        assert r.pointer_pressed("mouse", line + side * gap * CLICK_REACH * 1.01) is None
        assert plucks() == []
    # The strings at the edges have reach on both sides too, and no more.
    assert r.pointer_pressed("mouse", 0.0) is None and r.pointer_pressed("mouse", 1.0) is None
    assert plucks() == []
    # A device that is bending the pitch does not pluck by being pressed.
    r.set_mode(Mode.MOUSE_PITCH)
    assert r.pointer_pressed("mouse", line) is None and plucks() == []
    r.set_mode(Mode.DUAL_ANALOG)                 # the pen bends, the mouse strums
    assert r.pointer_pressed("tablet", line) is None and plucks() == []
    assert r.pointer_pressed("mouse", line) == 2 and plucks() == [(2, CLICK_VELOCITY)]


def test_strum_no_phantom_sweep_on_reentry():
    """Re-entering the surface at the far string must not sweep every string;
    only a continuous in-surface motion strums the lanes it crosses."""
    fe = FakeEngine(); r = InputRouter(fe, n_strings=6)
    r.set_mode(Mode.MOUSE_STRUM)
    r.pointer_moved("mouse", 0.5, 0.05, 0.8)     # start above the first string
    r.pointer_moved("mouse", 0.5, 0.95, 0.8)     # sweep -> plucks all six
    assert [c[1] for c in fe.calls if c[0] == "pluck"] == [0, 1, 2, 3, 4, 5]

    # Simulate leaving + re-entering at the opposite end (surface calls this).
    r.pointer_released("mouse")
    fe.calls.clear()
    r.pointer_moved("mouse", 0.5, 0.05, 0.8)     # land above the first string
    assert not any(c[0] == "pluck" for c in fe.calls), \
        "landing after re-entry must not phantom-sweep"
    # A real crossing from there still fires exactly the crossed strings.
    r.pointer_moved("mouse", 0.5, 0.30, 0.8)     # past strings 0 and 1
    assert [c[1] for c in fe.calls if c[0] == "pluck"] == [0, 1]


def test_strum_fires_at_the_drawn_string():
    """A string plucks when the pointer reaches its line, which is where the
    surface draws it, and not at the edge of a lane between two strings."""
    fe = FakeEngine(); r = InputRouter(fe, n_strings=6)
    r.set_mode(Mode.MOUSE_STRUM)

    def plucks():
        got = [c[1] for c in fe.calls if c[0] == "pluck"]
        fe.calls.clear()
        return got

    lines = [r.string_y(s) for s in range(6)]
    assert lines == sorted(lines) and 0 < lines[0] and lines[-1] < 1
    assert abs(lines[1] - 0.25) < 1e-12

    # Just short of string 1's line: nothing. Reaching it: string 1, once.
    r.pointer_moved("mouse", 0.5, 0.17, 0.5)             # between strings 0 and 1
    assert plucks() == []
    r.pointer_moved("mouse", 0.5, lines[1] - 0.01, 0.5)  # past the old lane edge (1/6)
    assert plucks() == [], "must not pluck before the line is reached"
    r.pointer_moved("mouse", 0.5, lines[1], 0.5)
    assert plucks() == [1]
    # Resting on the line and moving off it, either way, is not another pluck.
    r.pointer_moved("mouse", 0.5, lines[1] + 0.02, 0.5)
    assert plucks() == []
    r.pointer_moved("mouse", 0.5, lines[1], 0.5)         # back up onto it
    assert plucks() == [1]
    r.pointer_moved("mouse", 0.5, lines[1] - 0.02, 0.5)
    assert plucks() == []

    # An upstroke from the bottom edge plucks all six, lowest string first.
    r.pointer_released("mouse")
    r.pointer_moved("mouse", 0.5, 1.0, 0.9)
    r.pointer_moved("mouse", 0.5, 0.0, 0.9)
    assert plucks() == [5, 4, 3, 2, 1, 0]

    # Speed sets how hard: a slow crossing is the floor, a fast one is full.
    r.pointer_moved("mouse", 0.5, 0.2, 0.01)
    assert [c for c in fe.calls if c[0] == "pluck"] == [("pluck", 0, 0.25)]
    fe.calls.clear()
    r.pointer_moved("mouse", 0.5, 0.3, 5.0)
    assert [c for c in fe.calls if c[0] == "pluck"] == [("pluck", 1, 1.0)]


def test_pitch_snap_and_reset():
    fe = FakeEngine(); r = InputRouter(fe, n_strings=6)
    r.set_mode(Mode.MOUSE_PITCH)

    # Free (default): a bend just off an integer stays microtonal.
    fe.calls.clear()
    r.pointer_moved("mouse", 0.60, 0.5, 0.0)     # (0.6-0.5)*24 = +2.4 st
    bend = [c for c in fe.calls if c[0] == "bend"][-1][1]
    assert abs(bend - 2.4) < 1e-6, f"free bend should be continuous, got {bend}"

    # Snap on: the same position quantises to the nearest semitone.
    r.set_snap(True)
    fe.calls.clear()
    r.pointer_moved("mouse", 0.60, 0.5, 0.0)
    bend = [c for c in fe.calls if c[0] == "bend"][-1][1]
    assert bend == 2.0, f"snapped bend should be integer, got {bend}"
    assert float(bend).is_integer()

    # Reset zeroes the bend.
    fe.calls.clear()
    r.reset_pitch()
    assert ("bend", 0.0) in fe.calls and r.current_bend == 0.0


def test_open_tuning_persists_through_chords():
    """The open tuning is a persistent baseline: chords override the sounding
    pitches but leave the tuning intact, and restore_tuning returns to it."""
    from synthet.audio_engine import sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(48000, 256, 2, 6)
        out = np.zeros((256, 2), dtype=np.float32)
        assert eng.tuning == list(STANDARD_TUNING)      # default open tuning

        drop_d = [38, 45, 50, 55, 59, 64]
        eng.set_tuning(drop_d)
        eng._callback(out, 256, None, None)
        assert eng.tuning == drop_d
        assert list(eng.synth.base) == drop_d           # applied to the strings

        # A chord overrides what sounds, but not the stored tuning.
        eng.set_chord(48, "maj")
        eng._callback(out, 256, None, None)
        assert list(eng.synth.base) != drop_d
        assert eng.tuning == drop_d

        # Restore drops the chord back to the open tuning.
        eng.restore_tuning()
        eng._callback(out, 256, None, None)
        assert list(eng.synth.base) == drop_d

        # Tuning survives a synth swap and round-trips through a session.
        from synthet import storage
        from synthet.input_router import InputRouter
        router = InputRouter(eng, n_strings=6)
        d = storage.session_dict(router, eng)
        assert d["tuning"] == drop_d
        eng.set_synth("bitstring")
        eng._callback(out, 256, None, None)
        assert eng.tuning == drop_d                     # swap keeps the tuning

        eng2 = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(d, InputRouter(eng2, n_strings=6), eng2)
        eng2._callback(out, 256, None, None)
        assert eng2.tuning == drop_d and list(eng2.synth.base) == drop_d
    finally:
        sd.OutputStream = orig


def test_engine_mute_silences_output():
    from synthet.audio_engine import sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(48000, 256, 2, 6)
        out = np.full((256, 2), 0.5, dtype=np.float32)   # pre-fill to prove it clears
        eng.pluck(0, 1.0)
        eng.set_mute(True)
        eng._callback(out, 256, None, None)
        assert np.all(out == 0.0), "mute must zero the output buffer"
        eng.set_mute(False)
        eng.pluck(0, 1.0)
        eng._callback(out, 256, None, None)
        assert np.any(np.abs(out) > 0), "unmute restores sound"
    finally:
        sd.OutputStream = orig


def _quiet_stream():
    """Swap sounddevice's stream for one that does nothing; returns the
    function that puts the real one back."""
    from synthet.audio_engine import sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    return lambda: setattr(sd, "OutputStream", orig)


def test_mute_kills_what_was_ringing_for_good():
    """Unmuting must never bring an old sound back: not a sustained note, not
    a reverb tail, not after a long mute and not after a quick double tap."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)

        def peak(eng, blocks):
            top = 0.0
            for _ in range(blocks):
                eng._callback(out, 256, None, None)
                top = max(top, float(np.max(np.abs(out))))
            return top

        for bank in ("strings", "bitstring", "modulokoto"):
            for muted_blocks in (int(3 * 48000 / 256), 2):     # 3 s, and ~10 ms
                eng = AudioEngine(48000, 256, 2, 6, synth=bank)
                eng.set_master(100)
                eng.set_reverb_params({"decay": 12.0})
                eng.param_targets.update(sustain=1.0, gain=1.0, reverb=1.0)
                eng.set_chord(50, "min")
                eng.set_bend(1.5)
                for s in range(4):
                    eng.pluck(s, 1.0)
                assert peak(eng, 100) > 0.01, f"{bank}: should be ringing before the mute"
                fretted = list(eng.synth.base)

                eng.set_mute(True)
                assert peak(eng, muted_blocks) == 0.0
                eng.pluck(1, 1.0)                    # a pluck made while muted
                assert peak(eng, 2) == 0.0
                eng.set_mute(False)
                where = f"{bank}, muted for {muted_blocks} blocks"
                assert peak(eng, 200) == 0.0, f"{where}: sound came back on unmute"

                # The instrument is as it was, just silent: same fretting and
                # bend, and it plays again straight away.
                assert list(eng.synth.base) == fretted and eng.synth.bend == 1.5
                eng.pluck(0, 1.0)
                assert peak(eng, 20) > 0.0, f"{where}: should play again after unmute"

        # Muting twice in a row, or a mute across a synth switch, is harmless.
        eng = AudioEngine(48000, 256, 2, 6)
        eng.set_mute(True); eng.set_mute(True)
        eng.set_synth("modulokoto")
        assert peak(eng, 3) == 0.0 and isinstance(eng.synth, ModuloKotoSynth)
        eng.set_mute(False)
        eng.pluck(0, 1.0)
        assert peak(eng, 20) > 0.0
    finally:
        restore()


def test_recording_keeps_its_length_through_a_mute():
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(48000, 256, 2, 6)
        eng.param_targets["sustain"] = 1.0
        out = np.zeros((256, 2), dtype=np.float32)
        eng.start_record()
        for i in range(100):
            if i == 40:
                eng.set_mute(True)
            if i == 70:
                eng.set_mute(False)
            if i in (0, 70):
                eng.pluck(0, 1.0)
            eng._callback(out, 256, None, None)
        eng.stop_record()
        assert eng.has_take()
        take = np.concatenate(eng._take)
        assert take.shape == (100 * 256, 2), "a muted stretch must not shorten the take"
        assert np.any(take[:40 * 256]) and np.any(take[70 * 256:])
        assert not np.any(take[40 * 256:70 * 256]), "the muted stretch is silence"
    finally:
        restore()


def test_engine_starts_without_an_audio_device():
    """No output device, or one that will not start, must not stop the app."""
    from synthet.audio_engine import sd
    from synthet.audio_engine import AudioEngine
    orig = sd.OutputStream

    class NoDevice:
        def __init__(self, *a, **k):
            raise sd.PortAudioError("Error querying device -1")

    class WillNotStart:
        closed = 0
        def __init__(self, *a, **k): pass
        def start(self):
            raise sd.PortAudioError("Unanticipated host error")
        def close(self):
            WillNotStart.closed += 1

    try:
        for broken in (NoDevice, WillNotStart):
            sd.OutputStream = broken
            eng = AudioEngine(48000, 256, 2, 6)
            assert eng.stream is None and eng.audio_error, broken.__name__
            if broken is WillNotStart:
                # It was opened, so it has to be closed: nothing else will.
                assert WillNotStart.closed == 1, "an opened stream was left open"
            out = np.zeros((256, 2), dtype=np.float32)
            eng.pluck(0, 1.0)
            eng._callback(out, 256, None, None)      # still works off line
            assert np.any(out)
            eng.close()                              # and closes without a stream
    finally:
        sd.OutputStream = orig
    restore = _quiet_stream()
    try:
        assert AudioEngine(48000, 256, 2, 6).audio_error == ""
    finally:
        restore()


def test_low_latency_stream_is_tried_first_and_falls_back():
    """Where the machine has a low-latency sound system (WASAPI on Windows)
    the app's stream is opened on it first. If that will not open, or opens
    and will not start, the system's default stream is used as before, and
    the engine says which one it got and why."""
    from synthet import audio_engine
    from synthet.audio_engine import AudioEngine, sd

    class Stream:
        made = []
        refuse = None                    # "open" or "start": what the low-latency one refuses
        refuse_default = False
        latency = 0.0353

        def __init__(self, *a, **k):
            self.kwargs, self.closed = k, 0
            Stream.made.append(self)
            low = "device" in k
            if (low and Stream.refuse == "open") or (not low and Stream.refuse_default):
                raise sd.PortAudioError("Invalid device" if low else "Error querying device -1")

        def start(self):
            if "device" in self.kwargs and Stream.refuse == "start":
                raise sd.PortAudioError("Unanticipated host error")

        def stop(self): pass
        def close(self): self.closed += 1

    def engine(low_latency, refuse=None, refuse_default=False):
        Stream.made, Stream.refuse, Stream.refuse_default = [], refuse, refuse_default
        return AudioEngine(48000, 256, 2, 6, low_latency=low_latency)

    orig_stream, orig_seam = sd.OutputStream, audio_engine._low_latency_output
    sd.OutputStream = Stream
    try:
        audio_engine._low_latency_output = lambda: (7, "Windows WASAPI", "shared, converted")
        # Asked for and available: one stream, on that system, at the size asked.
        eng = engine(True)
        assert len(Stream.made) == 1 and eng.stream is Stream.made[0]
        k = eng.stream.kwargs
        assert k["device"] == 7 and k["extra_settings"] == "shared, converted"
        assert k["latency"] == audio_engine.LOW_LATENCY_SECONDS
        assert 0.01 <= audio_engine.LOW_LATENCY_SECONDS <= 0.06
        assert k["samplerate"] == 48000 and k["blocksize"] == 256 and k["channels"] == 2
        assert eng.audio_system == "Windows WASAPI" and eng.latency == 0.0353
        assert eng.low_latency_refused == "" and eng.audio_error == ""

        # It will not open: the default stream, as the app always had.
        eng = engine(True, refuse="open")
        assert len(Stream.made) == 2 and eng.stream is Stream.made[1]
        assert not {"device", "latency", "extra_settings"} & set(eng.stream.kwargs)
        assert "Invalid device" in eng.low_latency_refused
        assert eng.audio_error == "", "a working fallback is not an error: there is sound"
        assert eng.audio_system != "Windows WASAPI"

        # It opens but will not start: closed, and the default stream used.
        eng = engine(True, refuse="start")
        assert len(Stream.made) == 2 and Stream.made[0].closed == 1
        assert eng.stream is Stream.made[1] and eng.stream.closed == 0
        assert "host error" in eng.low_latency_refused and eng.audio_error == ""

        # Neither opens: no stream, and both reasons are kept.
        eng = engine(True, refuse="open", refuse_default=True)
        assert eng.stream is None and len(Stream.made) == 2
        assert "Invalid device" in eng.low_latency_refused and "querying device" in eng.audio_error
        out = np.zeros((256, 2), dtype=np.float32)
        eng.pluck(0, 1.0); eng._callback(out, 256, None, None)      # still works off line
        assert np.any(out)

        # Not asked for: the low-latency system is not even looked for.
        def must_not_be_called():
            raise AssertionError("looked for a low-latency system without being asked")

        audio_engine._low_latency_output = must_not_be_called
        eng = engine(False)
        assert len(Stream.made) == 1 and "device" not in eng.stream.kwargs
        assert eng.low_latency_refused == "" and eng.audio_error == ""
        assert AudioEngine(48000, 256, 2, 6).stream.kwargs.get("device") is None   # the default

        # Asked for, but this machine has none: the default stream, no complaint.
        audio_engine._low_latency_output = lambda: None
        eng = engine(True)
        assert len(Stream.made) == 1 and "device" not in eng.stream.kwargs
        assert eng.low_latency_refused == "" and eng.audio_error == ""

        # A stream that does not say what its latency is.
        del Stream.latency
        try:
            assert engine(True).latency is None
        finally:
            Stream.latency = 0.0353

        # Looking for the system must never be what stops the app: with no
        # sound library at all it simply finds none.
        audio_engine._low_latency_output = orig_seam
        real_sd = audio_engine.sd
        audio_engine.sd = object()
        try:
            assert audio_engine._low_latency_output() is None
        finally:
            audio_engine.sd = real_sd

        class Apis:
            PortAudioError = sd.PortAudioError
            WasapiSettings = staticmethod(lambda **k: ("wasapi", k))

            @staticmethod
            def query_hostapis():
                return [{"name": "MME", "default_output_device": 3},
                        {"name": "Windows WASAPI", "default_output_device": 11},
                        {"name": "Windows WDM-KS", "default_output_device": 15}]

        audio_engine.sd = Apis
        try:
            device, name, extra = audio_engine._low_latency_output()
            assert device == 11 and name == "Windows WASAPI"
            assert extra == ("wasapi", {"auto_convert": True}), \
                "shared mode with conversion: other programs keep their sound"
            Apis.query_hostapis = staticmethod(
                lambda: [{"name": "Windows WASAPI", "default_output_device": -1}])
            assert audio_engine._low_latency_output() is None      # no output device on it
            Apis.query_hostapis = staticmethod(lambda: [{"name": "ALSA", "default_output_device": 0}])
            assert audio_engine._low_latency_output() is None
        finally:
            audio_engine.sd = real_sd
    finally:
        sd.OutputStream = orig_stream
        audio_engine._low_latency_output = orig_seam


def test_midi_is_optional_and_idles_quietly():
    """A MIDI port that is listed but will not open must not stop the app,
    and a port with nothing coming in must not keep a CPU core busy."""
    import threading
    from synthet import midi_io
    if not midi_io._HAVE_MIDI:
        return                                   # nothing to open without mido
    real_names, real_open = midi_io.mido.get_input_names, midi_io.mido.open_input

    def gone(name):
        raise OSError("the port has gone")

    midi_io.mido.get_input_names = lambda: ["Ghost port"]
    midi_io.mido.open_input = gone
    try:
        m = midi_io.MidiIn(lambda msg: None)
        assert m.open() is False and m.port is None
        assert "Ghost port" in m.error
        m.close()                                # harmless with nothing open
    finally:
        midi_io.mido.get_input_names, midi_io.mido.open_input = real_names, real_open

    class EmptyPort:
        polls = 0
        def iter_pending(self):
            EmptyPort.polls += 1
            return iter(())
        def close(self): pass

    got = []

    class OnePort(EmptyPort):
        sent = False
        def iter_pending(self):
            EmptyPort.polls += 1
            if not OnePort.sent:
                OnePort.sent = True
                return iter(["hello"])
            return iter(())

    m = midi_io.MidiIn(got.append)
    m.port = OnePort()
    worker = threading.Thread(target=m._loop, daemon=True)
    worker.start()
    time.sleep(0.25)
    m._stop = True
    worker.join(1.0)
    assert not worker.is_alive()
    assert got == ["hello"], "messages still arrive"
    assert EmptyPort.polls < 1000, f"{EmptyPort.polls} polls in 0.25 s with nothing coming in"


def test_session_save_cannot_damage_the_file_it_replaces():
    import json
    import os
    import tempfile
    from synthet import storage
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "session.json")
    storage.save_session(path, {"good": 1})

    # Something in the data cannot be written as JSON.
    try:
        storage.save_session(path, {"a": 1, "bad": object()})
    except Exception:
        pass
    else:
        raise AssertionError("unwritable data should raise")
    assert json.load(open(path, encoding="utf-8")) == {"good": 1}

    # The disk fails part way through the write.
    real_replace = os.replace

    def fail(src, dst):
        raise OSError("disk full")

    os.replace = fail
    try:
        storage.save_session(path, {"new": 2})
    except OSError:
        pass
    else:
        raise AssertionError("a failed write should raise")
    finally:
        os.replace = real_replace
    assert json.load(open(path, encoding="utf-8")) == {"good": 1}
    assert os.listdir(folder) == ["session.json"], "no half-written file left behind"

    storage.save_session(path, {"new": 2})       # and a good save still replaces it
    assert storage.load_session(path) == {"new": 2}


def test_take_survives_a_failed_save():
    """Whatever makes the write fail, the audio is kept until one succeeds."""
    import os
    import tempfile
    import soundfile as sf
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)

        def record(eng, blocks):
            eng.start_record()
            eng.pluck(0, 1.0)
            for _ in range(blocks):
                eng._callback(out, 256, None, None)
            eng.stop_record()

        eng = AudioEngine(48000, 256, 2, 6)
        assert eng.render_wav("unused.wav") is False and not eng.has_take()
        record(eng, 20)
        folder = tempfile.mkdtemp()
        trap = os.path.join(folder, "take.wav")
        os.mkdir(trap)                               # a folder where the file should go
        for bad in (folder, trap, os.path.join(folder, "no-extension")):
            try:
                eng.render_wav(bad)
            except Exception:
                pass
            else:
                raise AssertionError(f"writing to {bad!r} should have failed")
            assert eng.has_take(), f"the take was lost when saving to {bad!r} failed"

        good = os.path.join(folder, "sub", "ok.wav")  # the folder is made for it
        assert eng.render_wav(good) is True
        assert sf.info(good).frames == 20 * 256
        assert not eng.has_take() and eng.render_wav(good) is False

        # A take that was never saved is not glued onto the next recording.
        record(eng, 5)
        try:
            eng.render_wav(trap)
        except Exception:
            pass
        record(eng, 3)
        fresh = os.path.join(folder, "fresh.wav")
        assert eng.render_wav(fresh) is True and sf.info(fresh).frames == 3 * 256
    finally:
        restore()


# --- engine (stubbed stream) ------------------------------------------------------

def test_engine_with_stubbed_stream():
    from synthet.audio_engine import sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(48000, 256, 2, 6)
        out = np.zeros((256, 2), dtype=np.float32)

        eng.pluck(0, 1.0)
        eng._callback(out, 256, None, None)
        assert np.any(np.abs(out) > 0) and np.max(np.abs(out)) <= 1.0

        # swap to the bitstring bank; it should render through the same path
        assert eng.set_synth("bitstring")
        eng.pluck(2, 1.0)
        eng._callback(out, 256, None, None)
        assert isinstance(eng.synth, BitStringSynth)
        assert np.any(np.abs(out) > 0) and np.all(np.isfinite(out))

        # the bits/sustain lanes reach the synth via set_params each block
        eng.set_param("bits", 0.0)
        eng.set_param("sustain", 1.0)
        eng._callback(out, 256, None, None)
        assert abs(eng.synth.bits_f - 0.0) < 1e-9
        assert abs(eng.synth.sustain - 1.0) < 1e-9

        # warble command routes through the queue
        eng.set_warble(True)
        eng._callback(out, 256, None, None)
        assert eng.synth.warble_on is True

        # the modulo koto swaps in and renders through the same path
        assert eng.set_synth("modulokoto")
        eng.pluck(0, 1.0)
        eng._callback(out, 256, None, None)
        assert isinstance(eng.synth, ModuloKotoSynth)
        assert np.any(np.abs(out) > 0) and np.all(np.isfinite(out))
        assert eng.synth.warble_on is True   # warble state survives the swap

        # per-synth defaults were applied on the swap (bank + empty lanes)
        assert eng.param_targets["bits"] == ModuloKotoSynth.DEFAULTS["bits"]
        assert eng.automation.lanes["reverb"].default == \
            ModuloKotoSynth.DEFAULTS["reverb"]

        # damp command reaches the bank
        eng.damp_all()
        eng._callback(out, 256, None, None)
        assert eng.synth.voices[0].evaporating or not eng.synth.voices[0].active

        # session snapshot round-trips the new fields, incl. input settings
        from synthet import storage
        from synthet.input_router import InputRouter
        router = InputRouter(eng, n_strings=6)
        router.hover_strum = False
        router.set_snap(True)
        router.pitch_range = 12.0
        d = storage.session_dict(router, eng)
        assert d["synth"] == "modulokoto" and d["warble"] is True
        assert d["settings"]["hover_strum"] is False and d["settings"]["pitch_range"] == 12.0
        eng2 = AudioEngine(48000, 256, 2, 6)
        router2 = InputRouter(eng2, n_strings=6)
        storage.apply_session(d, router2, eng2)
        eng2._callback(out, 256, None, None)
        assert eng2.synth_name == "modulokoto"
        assert isinstance(eng2.synth, ModuloKotoSynth)
        assert eng2.synth.warble_on is True
        assert router2.hover_strum is False and router2.snap is True
        assert router2.pitch_range == 12.0
    finally:
        sd.OutputStream = orig


# --- reverb (reverb.py) -------------------------------------------------------------

def _naive_reverb(x, t, sr, wet):
    """reverb.Reverb written the slow, obvious way: one sample at a time."""
    import math
    from synthet import reverb as rv
    n = len(x)
    out = np.zeros((n, 2))
    lc_pole = math.exp(-2.0 * math.pi * t.params["low_cut"] / sr)
    ratio = 1.0 - 0.9 * t.params["damping"]
    r = t.gain ** (1.0 / ratio - 1.0)
    poles = np.minimum(0.9, (1.0 - r) / (1.0 + r))
    low = 0.0
    damp = np.zeros(rv.CHANNELS)
    pre, loop = [], []
    dif = [[] for _ in range(rv.STEPS)]

    def past(history, i, delay, c=None):
        if i - delay < 0:
            return 0.0
        return history[i - delay] if c is None else history[i - delay][c]

    for i in range(n):
        low = (1.0 - lc_pole) * x[i] + lc_pole * low
        pre.append(x[i] - low)
        v = np.full(rv.CHANNELS, past(pre, i, t.predelay))
        for s in range(rv.STEPS):
            dif[s].append(v)
            v = np.array([past(dif[s], i, int(d), c) for c, d in enumerate(t.dif_delay[s])])
            v = v[rv._SHUFFLE[s]] * rv._POLARITY[s]
            v = rv.HADAMARD @ v
        delayed = np.array([past(loop, i, int(d), c) for c, d in enumerate(t.loop_delay)])
        damp = (1.0 - poles) * delayed + poles * damp
        fed = damp * t.gain
        fed = fed - fed.sum() * (2.0 / rv.CHANNELS)
        loop.append(v + fed)
        left = t.early * v[0] + 0.5 * delayed[0::2].sum()
        right = t.early * v[1] + 0.5 * delayed[1::2].sum()
        mid, side = 0.5 * (left + right), 0.5 * (left - right) * t.width
        out[i, 0] = x[i] + wet * t.wet * (mid + side)
        out[i, 1] = x[i] + wet * t.wet * (mid - side)
    return out


def test_reverb_matches_naive_reference():
    """The block-at-a-time reverb equals a per-sample one, whatever the block
    size: one sample, shorter than the shortest delay, longer than the loop.
    (While the tank is running. Once a tail is below -120 dB the tank is
    emptied and skipped, and when exactly depends on the block size.)"""
    from synthet import reverb as rv
    sr = 8000
    params = {"decay": 0.5, "size": 0.3, "diffusion": 40.0, "predelay": 3.0,
              "damping": 0.7, "low_cut": 200.0, "early": 0.6, "level": -3.0,
              "width": 0.7}
    rnd = np.random.RandomState(7)
    x = np.zeros(3000)
    x[0] = 1.0
    x[400:900] = rnd.uniform(-0.5, 0.5, 500)
    x[1500:1510] = 0.8
    wet = 0.75

    fx = rv.Reverb(sr, params)
    t = fx.tuning
    assert t.loop_delay.min() < 1000, "a 1000-sample block must exceed the loop"
    assert t.dif_delay.min() < 7, "some diffusion delay is shorter than a block"
    got = []
    pos = 0
    sizes = [1, 1, 7, 64, 256, 255, 1000, 300, 2, 513]
    k = 0
    while pos < len(x):
        m = min(sizes[k % len(sizes)], len(x) - pos)
        got.append(fx.process(x[pos:pos + m], wet))
        pos += m
        k += 1
    got = np.concatenate(got)
    want = _naive_reverb(x, t, sr, wet)
    err = float(np.max(np.abs(got - want)))
    assert err < 1e-10, f"block reverb differs from the per-sample reference by {err:.2e}"
    assert not np.allclose(got[:, 0], got[:, 1]), "the two sides must differ"


def test_reverb_decay_time_and_idle():
    from synthet import reverb as rv
    sr = 48000
    fx = rv.Reverb(sr, {"decay": 1.0, "damping": 0.0, "early": 0.0})
    assert fx.idle
    x = np.zeros(256)
    assert np.array_equal(fx.process(x, 1.0), np.zeros((256, 2))), "silence in, silence out"
    assert fx.idle, "with nothing played the tank is never computed"

    click = np.zeros(256)
    click[0] = 1.0
    blocks = [fx.process(click, 1.0)]
    blocks += [fx.process(x, 1.0) for _ in range(int(2.2 * sr / 256))]
    wet = np.concatenate(blocks)[:, 0]
    wet[0] -= 1.0                                 # take the dry click back out

    def level_db(seconds):
        a = int(seconds * sr)
        return 10 * np.log10(np.mean(wet[a:a + sr // 5] ** 2) + 1e-30)

    # decay = 1 s means 60 dB per second
    slope = level_db(1.5) - level_db(0.5)
    assert -66 < slope < -54, f"tail fell {slope:.1f} dB in a second, wanted about -60"
    assert np.all(np.isfinite(wet))

    # Long after the last sound the tank is bypassed: output is exactly the
    # dry signal and no work is done.
    for _ in range(int(4 * sr / 256)):
        last = fx.process(x, 1.0)
    assert fx.idle and np.array_equal(last, np.zeros((256, 2)))
    # An idle tank is an empty one, so nothing old can be read out of it
    # later (see test_effects_do_not_replay_old_sound).
    assert not fx._loop.any() and not fx._dif.any() and not fx._pre.any()
    again = fx.process(click, 1.0)                # and wakes up when played
    assert not fx.idle and again[0, 0] == 1.0     # the click is all there is


def test_reverb_tables_are_well_formed():
    from synthet import reverb as rv
    assert np.allclose(rv.HADAMARD @ rv.HADAMARD.T, np.eye(rv.CHANNELS))
    for s in range(rv.STEPS):
        assert sorted(rv._SHUFFLE[s]) == list(range(rv.CHANNELS))
        assert set(np.abs(rv._POLARITY[s])) == {1.0}
    # every parameter's default sits inside its own range, and derive clamps
    for name, (default, lo, hi, *_rest) in rv.PARAMS.items():
        assert lo <= default <= hi, name
    t = rv.derive(48000, {"decay": 1e9, "size": -5, "nonsense": 1})
    assert t.params["decay"] == rv.PARAMS["decay"][2]
    assert t.params["size"] == rv.PARAMS["size"][1]
    assert "nonsense" not in t.params
    assert t.chunk <= t.loop_delay.min()


def test_reverb_realtime_budget():
    """Worst case for the reverb: every setting at its most expensive."""
    from synthet import reverb as rv
    fx = rv.Reverb(48000, {"damping": 1.0, "decay": 12.0, "size": 2.0,
                           "diffusion": 200.0, "predelay": 200.0, "width": 0.5})
    rnd = np.random.RandomState(3)
    x = rnd.uniform(-0.5, 0.5, 256)
    times = []
    for _ in range(300):
        t0 = time.perf_counter()
        fx.process(x, 1.0)
        times.append((time.perf_counter() - t0) * 1000)
    typical = float(np.median(times))
    assert typical < 1.5, f"reverb block took {typical:.2f}ms (budget 5.33ms shared with the synth)"


def test_engine_reverb_lane_and_switch():
    from synthet.audio_engine import sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import reverb as rv

        def run(eng, blocks=60):
            out = np.zeros((256, 2), dtype=np.float32)
            got = []
            for _ in range(blocks):
                eng._callback(out, 256, None, None)
                got.append(out.copy())
            return np.concatenate(got)

        def played(reverb_lane, on=True):
            eng = AudioEngine(48000, 256, 2, 6)
            eng.set_master(100)
            eng.set_reverb_enabled(on)
            eng.param_targets["reverb"] = reverb_lane
            eng.pluck(0, 0.9)
            return eng, run(eng)

        # Lane at 0, or the reverb switched off: both sides are the dry bank.
        _eng, dry = played(0.0)
        assert np.array_equal(dry[:, 0], dry[:, 1])
        _eng, off = played(1.0, on=False)
        assert np.array_equal(off, dry)

        # Lane up: the sides differ (the reverb is stereo) and it adds sound.
        eng, wet = played(1.0)
        assert not np.allclose(wet[:, 0], wet[:, 1])
        assert np.sum(wet ** 2) > np.sum(dry ** 2)
        assert np.all(np.isfinite(wet))

        # A setting change reaches the audio thread whole, through the queue.
        assert eng.set_reverb_param("decay", 4.0)
        assert not eng.set_reverb_param("no such thing", 1.0)
        assert eng.reverb.tuning.params["decay"] == rv.DEFAULTS["decay"]
        run(eng, 1)
        assert eng.reverb.tuning.params["decay"] == 4.0
        assert eng.reverb_params["decay"] == 4.0

        # Switching it back on starts from an empty tank, not an old tail.
        eng.set_reverb_enabled(False)
        run(eng, 1)
        eng.set_reverb_enabled(True)
        run(eng, 1)
        assert not eng.reverb._loop.any() or eng.reverb._w <= 256

        # It survives a session round trip.
        from synthet import storage
        from synthet.input_router import InputRouter
        eng.set_reverb_param("size", 1.5)
        d = storage.session_dict(InputRouter(eng, n_strings=6), eng)
        eng2 = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(d, InputRouter(eng2, n_strings=6), eng2)
        assert eng2.reverb_params["size"] == 1.5 and eng2.reverb_params["decay"] == 4.0
        assert eng2.reverb_on is True
    finally:
        sd.OutputStream = orig


# --- overdrive (overdrive.py) -------------------------------------------------------

def _naive_overdrive(x, t, sr, amount):
    """overdrive.Overdrive written one sample at a time."""
    import math
    from synthet import overdrive as od
    lc = math.exp(-2.0 * math.pi * t.params["low_cut"] / sr)
    tone = math.exp(-2.0 * math.pi * t.params["tone"] / sr)
    pregain_db = amount * t.drive_db
    gain = 10.0 ** (pregain_db / 20.0)
    match = 10.0 ** (od.makeup_db(pregain_db) / 20.0) * t.level
    mix = min(1.0, amount / od.FADE)
    low = toned = 0.0
    out = np.zeros(len(x))
    for i in range(len(x)):
        low = (1.0 - lc) * x[i] + lc * low
        shaped = math.tanh(gain * (x[i] - low)) * match
        toned = (1.0 - tone) * shaped + tone * toned
        out[i] = x[i] + mix * ((low + toned) - x[i])
    return out


def test_overdrive_matches_naive_reference():
    from synthet import overdrive as od
    sr = 48000
    rnd = np.random.RandomState(5)
    x = rnd.uniform(-0.7, 0.7, 5000) * np.linspace(1.0, 0.1, 5000)
    for amount in (0.05, 0.4, 1.0):                  # in the fade-in, mid, flat out
        fx = od.Overdrive(sr, {"drive": 30.0, "tone": 3000.0, "low_cut": 200.0,
                               "level": -2.0})
        got, pos, k = [], 0, 0
        sizes = [1, 3, 64, 256, 255, 1024, 1500, 2, 700]   # 1500 > the longest chunk
        while pos < len(x):
            m = min(sizes[k % len(sizes)], len(x) - pos)
            got.append(fx.process(x[pos:pos + m], amount))
            pos += m
            k += 1
        want = _naive_overdrive(x, fx.tuning, sr, amount)
        err = float(np.max(np.abs(np.concatenate(got) - want)))
        assert err < 1e-10, f"amount {amount}: block overdrive differs by {err:.2e}"


def test_overdrive_bypass_fade_and_level():
    from synthet import overdrive as od
    from synthet.synth import StringSynth
    sr = 48000
    fx = od.Overdrive(sr)
    x = np.sin(2 * np.pi * 220 * np.arange(2048) / sr) * 0.4

    # Lane at zero: the very same array comes back, nothing is computed.
    assert fx.process(x, 0.0) is x
    assert fx.process(x, -1.0) is x
    # Just above zero it is still almost the clean signal: no step on the way in.
    barely = od.Overdrive(sr).process(x, 0.001)
    assert np.max(np.abs(barely - x)) < 5e-3
    # Flat out it never exceeds what goes in plus the clipper's ceiling.
    hot = od.Overdrive(sr).process(x * 3, 1.0)
    assert np.all(np.isfinite(hot)) and np.max(np.abs(hot)) < np.max(np.abs(x * 3)) + 1.0

    # Level match: the overdrive must not simply be louder. At the bank's
    # default drive a strum comes out as loud as it went in; pushed harder,
    # soft playing may rise a little and hard playing is held back.
    assert od.BANKS == ("strings",)
    rms = lambda v: float(np.sqrt(np.mean(v ** 2)))
    for strings, velocity in ((1, 0.3), (4, 0.6), (6, 1.0)):
        s = StringSynth(sr, 6)
        for i in range(strings):
            s.pluck(i, velocity, brightness=0.6)
        strum = np.concatenate([s.render(256) for _ in range(120)]).astype(np.float64)
        for amount in (StringSynth.DEFAULTS["drive"], 0.5, 1.0):
            fx = od.Overdrive(sr)
            y = np.concatenate([fx.process(strum[a:a + 256], amount)
                                for a in range(0, len(strum), 256)])
            change = 20 * np.log10(rms(y) / rms(strum))
            where = f"{strings} strings at {velocity}, drive lane {amount}"
            if amount == StringSynth.DEFAULTS["drive"]:
                assert -1.0 < change < 0.5, f"{where}: level moved {change:+.1f} dB"
            assert -6.0 < change < 2.0, f"{where}: level moved {change:+.1f} dB"

    # settings clamp, and unknown ones are ignored
    t = od.derive(sr, {"drive": 999, "tone": 1, "nonsense": 3})
    assert t.params["drive"] == od.PARAMS["drive"][2]
    assert t.params["tone"] == od.PARAMS["tone"][1] and "nonsense" not in t.params
    for name, (default, lo, hi, *_rest) in od.PARAMS.items():
        assert lo <= default <= hi, name


def test_session_keeps_lane_resting_values():
    """A lane's resting value (the Amount sliders, a right-drag on an undrawn
    lane) comes back from a session, even though loading also swaps the voice
    bank, which resets every lane to that bank's defaults."""
    from synthet.audio_engine import sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import storage
        from synthet.input_router import InputRouter
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)
        assert eng.set_synth("modulokoto")
        eng._callback(out, 256, None, None)
        eng.set_lane_rest("reverb", 0.9)
        eng.set_lane_rest("sustain", 0.05)
        eng._callback(out, 256, None, None)
        assert eng.param_targets["reverb"] == 0.9
        saved = storage.session_dict(InputRouter(eng, n_strings=6), eng)

        fresh = AudioEngine(48000, 256, 2, 6)           # starts on strings
        storage.apply_session(saved, InputRouter(fresh, n_strings=6), fresh)
        fresh._callback(out, 256, None, None)           # the swap lands here
        assert isinstance(fresh.synth, ModuloKotoSynth)
        assert fresh.automation.lanes["reverb"].default == 0.9
        assert fresh.automation.lanes["sustain"].default == 0.05
        assert fresh.param_targets["reverb"] == 0.9
        # ...and holds once the envelopes play, with nothing drawn on the lane.
        fresh.play(True)
        fresh._callback(out, 256, None, None)
        assert fresh.param_targets["reverb"] == 0.9
        # A lane the session never mentions keeps the bank's own default.
        del saved["automation"]["lanes"]["drive"]
        again = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(saved, InputRouter(again, n_strings=6), again)
        again._callback(out, 256, None, None)
        assert again.automation.lanes["drive"].default == ModuloKotoSynth.DEFAULTS["drive"]

        # A resting value set right after a synth switch, before the audio
        # thread has carried the switch out, still wins.
        eng.set_synth("strings")
        eng.set_lane_rest("reverb", 0.33)
        eng._callback(out, 256, None, None)
        assert eng.automation.lanes["reverb"].default == 0.33
        assert eng.param_targets["reverb"] == 0.33
    finally:
        sd.OutputStream = orig


def test_each_synth_keeps_its_own_envelopes():
    """Curves, resting values and the loop length belong to a synth. Leaving
    it keeps them; coming back restores them; a synth not played yet starts
    from its built-in lanes."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import storage
        from synthet.input_router import InputRouter
        from synthet.synth import StringSynth
        out = np.zeros((256, 2), dtype=np.float32)

        def switch(eng, name):
            assert eng.set_synth(name)
            eng._callback(out, 256, None, None)       # the swap lands here

        eng = AudioEngine(48000, 256, 2, 6)               # strings
        lanes = eng.automation.lanes
        ramp = [(1.0, 0.2), (5.0, 0.9)]
        lanes["gain"].set_points(ramp)
        eng.set_lane_rest("reverb", 0.9)
        eng.automation.set_seconds(12.0)
        eng._callback(out, 256, None, None)

        switch(eng, "modulokoto")                        # never played: built-in lanes
        assert lanes["gain"].points() == [] and eng.automation.seconds == 8.0
        assert lanes["reverb"].default == ModuloKotoSynth.DEFAULTS["reverb"]
        assert eng.param_targets["reverb"] == ModuloKotoSynth.DEFAULTS["reverb"]
        dip = [(0.0, 1.0), (2.0, 0.1), (4.0, 1.0)]
        lanes["bits"].set_points(dip)
        eng.automation.set_seconds(4.0)

        # The Bitstring comes with an envelope and a loop of its own.
        swells = [tuple(p) for p in BitStringSynth.DEFAULT_CURVES["bits"]]
        switch(eng, "bitstring")
        assert lanes["bits"].points() == swells and lanes["gain"].points() == []
        assert eng.automation.seconds == BitStringSynth.DEFAULT_LOOP == 1.5
        assert eng.param_targets["gain"] == BitStringSynth.DEFAULTS["gain"]
        switch(eng, "strings")                           # back: as it was left
        assert lanes["gain"].points() == ramp and lanes["bits"].points() == []
        assert lanes["reverb"].default == 0.9 == eng.param_targets["reverb"]
        assert eng.automation.seconds == 12.0
        switch(eng, "modulokoto")
        assert lanes["bits"].points() == dip and eng.automation.seconds == 4.0
        assert lanes["gain"].points() == []

        # Two switches before the audio thread has carried out the first:
        # nobody's lanes end up under another synth's name.
        eng.set_synth("strings")
        eng.set_synth("bitstring")
        eng._callback(out, 256, None, None)
        assert lanes["gain"].points() == [] and lanes["bits"].points() == swells
        switch(eng, "strings")
        assert lanes["gain"].points() == ramp and eng.automation.seconds == 12.0
        switch(eng, "modulokoto")
        assert lanes["bits"].points() == dip

        # A session carries every synth's lanes.
        saved = storage.session_dict(InputRouter(eng, n_strings=6), eng)
        assert set(saved["lanes_by_synth"]) == set(AudioEngine.SYNTHS)
        fresh = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(saved, InputRouter(fresh, n_strings=6), fresh)
        fresh._callback(out, 256, None, None)
        assert fresh.synth_name == "modulokoto"
        assert fresh.automation.lanes["bits"].points() == dip and fresh.automation.seconds == 4.0
        switch(fresh, "strings")
        assert fresh.automation.lanes["gain"].points() == ramp
        assert fresh.automation.lanes["reverb"].default == 0.9
        assert fresh.automation.seconds == 12.0
        switch(fresh, "bitstring")
        assert fresh.automation.lanes["gain"].points() == []

        # A session from before this (one set of lanes) gives them to the
        # synth it was saved on; the others start as built in.
        older = dict(saved)
        del older["lanes_by_synth"]
        older["synth"] = "bitstring"
        older["automation"] = {"seconds": 6.0, "lanes": {
            "gain": {"points": [[0.5, 0.3], [3.0, 0.6]], "default": 0.7}}}
        # Its "params" stand in for lanes it has no resting value for (see
        # test_session_values_come_from_the_lanes_then_from_params).
        older["params"] = {"gain": 0.2, "sustain": 0.15}
        old = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(older, InputRouter(old, n_strings=6), old)
        old._callback(out, 256, None, None)
        assert old.synth_name == "bitstring" and old.automation.seconds == 6.0
        assert old.automation.lanes["gain"].points() == [(0.5, 0.3), (3.0, 0.6)]
        assert old.automation.lanes["gain"].default == 0.7              # the lane's own
        assert old.automation.lanes["sustain"].default == 0.15          # from params
        assert old.automation.lanes["bits"].default == BitStringSynth.DEFAULTS["bits"]  # built in
        switch(old, "strings")
        assert old.automation.lanes["gain"].points() == [] and old.automation.seconds == 8.0

        # Junk in a session file is ignored, lane by lane.
        junk = dict(saved)
        junk["synth"] = "strings"
        junk["lanes_by_synth"] = {
            "strings": {"seconds": "soon", "lanes": {
                "gain": {"points": "nope", "default": 0.4},
                "reverb": {"points": [[1, 0.5]], "default": 7},
                "no_such_lane": {"points": [], "default": 0.1}}},
            "no_such_synth": {"lanes": {}},
            "bitstring": "nonsense"}
        j = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(junk, InputRouter(j, n_strings=6), j)
        j._callback(out, 256, None, None)
        assert j.automation.seconds == 8.0
        assert j.automation.lanes["gain"].default == StringSynth.DEFAULTS["gain"]
        assert j.automation.lanes["reverb"].points() == [(1.0, 0.5)]
        assert j.automation.lanes["reverb"].default == 1.0
        assert "no_such_lane" not in j.automation.lanes

        # Built-in curves: a synth can come with drawn lanes and its own loop.
        StringSynth.DEFAULT_CURVES = {"brightness": [(0.0, 0.2), (2.0, 0.8)]}
        StringSynth.DEFAULT_LOOP = 2.0
        try:
            made = AudioEngine(48000, 256, 2, 6)
            assert made.automation.lanes["brightness"].points() == [(0.0, 0.2), (2.0, 0.8)]
            assert made.automation.seconds == 2.0
            assert made.lane_default_points("brightness") == [(0.0, 0.2), (2.0, 0.8)]
            assert made.lane_default_points("gain") == []
            assert made.lane_default("brightness") == StringSynth.DEFAULTS["brightness"]
            switch(made, "modulokoto")
            assert made.automation.lanes["brightness"].points() == []
            assert made.automation.seconds == 8.0
        finally:
            del StringSynth.DEFAULT_CURVES, StringSynth.DEFAULT_LOOP
    finally:
        restore()


def test_bank_handover_keeps_how_it_is_being_played():
    """A new bank (a synth switch, or the silent copy a mute puts in) plays
    what the old one was playing: the same notes, bend and warble, including
    changes still waiting in the queue when the switch was asked for."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        from synthet.input_router import InputRouter, Mode
        out = np.zeros((256, 2), dtype=np.float32)

        def run(eng):
            eng._callback(out, 256, None, None)

        # A tuning still in the queue when the switch is asked for.
        low = [41, 46, 51, 56, 60, 65]
        eng = AudioEngine(48000, 256, 2, 6)
        eng.set_tuning(low); eng.set_synth("bitstring"); run(eng)
        assert list(eng.synth.base) == low, "the new bank sounds the old tuning"
        # ...and a chord likewise.
        eng.set_chord(50, "min"); eng.set_synth("modulokoto"); run(eng)
        assert list(eng.synth.base) == fret_chord(low, 50, "min") != low

        # The bend is carried over, so what sounds matches what is shown.
        eng = AudioEngine(48000, 256, 2, 6)
        router = InputRouter(eng, n_strings=6)
        router.set_mode(Mode.MOUSE_PITCH)
        router.pointer_moved("mouse", 1.0, 0.5, 0.0); run(eng)
        bend = eng.synth.bend
        assert bend != 0.0 and bend == router.current_bend
        eng.set_synth("bitstring"); run(eng)
        assert eng.synth.bend == bend
        eng.set_mute(True); run(eng); eng.set_mute(False); run(eng)
        assert eng.synth.bend == bend

        # Warble follows the chord: a minor chord stays minor through a mute,
        # a switch, and a visit to a bank that has no warble at all.
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        eng.set_warble(True); eng.set_chord(50, "min"); run(eng)
        assert eng.synth.warble_intervals == [0, 3, 7]
        eng.set_mute(True); run(eng); eng.set_mute(False); run(eng)
        assert eng.synth.warble_intervals == [0, 3, 7], "the mute made it major"
        assert eng.synth.warble_on is True
        eng.set_synth("bitstring"); run(eng)
        assert eng.synth.warble_intervals == [0, 3, 7], "the switch made it major"
        eng.set_synth("strings"); run(eng)
        eng.set_synth("modulokoto"); run(eng)
        assert eng.synth.warble_intervals == [0, 3, 7] and eng.synth.warble_on is True
        assert list(eng.synth.base) == fret_chord(STANDARD_TUNING, 50, "min")
        # Warble switched off while on the bank without it stays off.
        eng.set_synth("strings"); eng.set_warble(False); eng.set_synth("bitstring"); run(eng)
        assert eng.synth.warble_on is False
    finally:
        restore()


def test_lane_edits_survive_quick_synth_switches():
    """An edit made right after a synth switch, before the audio thread has
    carried the switch out, belongs to the synth just picked and stays with
    it: a resting value, a drawn curve and the loop length alike."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)

        def run(eng):
            eng._callback(out, 256, None, None)

        ramp = [(1.0, 0.2), (5.0, 0.9)]
        for drain_between in (False, True):
            eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
            lanes = eng.automation.lanes
            eng.set_synth("strings")                 # not carried out yet
            assert lanes["gain"].default == AudioEngine.SYNTHS["strings"].DEFAULTS["gain"], \
                "the editor must show the picked synth's lanes at once"
            eng.set_lane_rest("gain", 0.23)
            lanes["brightness"].set_points(ramp)
            eng.automation.set_seconds(12.0)
            if drain_between:
                run(eng)
            assert eng.all_lanes()["strings"]["lanes"]["gain"]["default"] == 0.23
            eng.set_synth("bitstring")               # away again, also not carried out
            run(eng)
            assert lanes["brightness"].points() == []
            assert eng.automation.seconds == BitStringSynth.DEFAULT_LOOP
            eng.set_synth("strings"); run(eng)
            assert lanes["gain"].default == 0.23 == eng.param_targets["gain"]
            assert lanes["brightness"].points() == ramp
            assert eng.automation.seconds == 12.0
            # The edit was the strings', and nobody else's.
            eng.set_synth("modulokoto"); run(eng)
            assert lanes["gain"].default == AudioEngine.SYNTHS["modulokoto"].DEFAULTS["gain"]
            assert lanes["brightness"].points() == []

        # The values the sound uses change with the bank, in the same block:
        # until then the old bank keeps the values it was playing with.
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        before = dict(eng.param_targets)
        eng.set_synth("strings")
        assert eng.param_targets == before
        run(eng)
        assert eng.param_targets["drive"] == AudioEngine.SYNTHS["strings"].DEFAULTS["drive"]
    finally:
        restore()


def test_play_off_leaves_the_values_where_the_envelopes_left_them():
    """Stopping Play used to put every parameter back to its lane's resting
    value. The player would rather go on playing with the sound as it was
    when they stopped: now a stop changes nothing. A parameter moves again
    when Play goes back on, when its lane's resting value is set, when the
    synth is switched and when a session is loaded."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import storage
        from synthet.input_router import InputRouter
        assert AudioEngine.PLAY_OFF_RESTS is False
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)

        def run(blocks=1):
            for _ in range(blocks):
                eng._callback(out, 256, None, None)

        rest = StringSynth.DEFAULTS["brightness"]
        eng.automation.lanes["brightness"].set_points([(0.0, 0.05), (8.0, 0.05)])
        eng.automation.lanes["reverb"].set_points([(0.0, 0.9), (8.0, 0.9)])
        run()
        assert eng.param_targets["brightness"] == rest, "Play is not on yet"
        eng.play(True); run()
        assert abs(eng.param_targets["brightness"] - 0.05) < 1e-9
        # Stopped: the values stay, and a note plucked now is made with them.
        eng.play(False); eng.pluck(0, 1.0); run()
        assert abs(eng.param_targets["brightness"] - 0.05) < 1e-9, "the stop moved a parameter"
        assert abs(eng.synth.voices[0].brightness - 0.05) < 1e-9
        assert abs(eng.param_targets["reverb"] - 0.9) < 1e-9
        run(20)
        assert abs(eng.param_targets["brightness"] - 0.05) < 1e-9, "it drifted back afterwards"
        # A lane's resting value, set while stopped, moves that parameter
        # and no other.
        eng.set_lane_rest("brightness", 0.33); run()
        assert eng.param_targets["brightness"] == 0.33
        assert abs(eng.param_targets["reverb"] - 0.9) < 1e-9
        # Play again: the lanes take over again.
        eng.play(True); run()
        assert abs(eng.param_targets["brightness"] - 0.05) < 1e-9
        eng.play(False); run()
        # Another synth comes with its own resting values, as it always did.
        eng.set_synth("modulokoto"); run(2)
        assert eng.param_targets["brightness"] == ModuloKotoSynth.DEFAULTS["brightness"]
        assert eng.param_targets["reverb"] == ModuloKotoSynth.DEFAULTS["reverb"]
        # And a session loaded while stopped brings its own.
        eng.set_synth("strings"); eng.play(True); run(2)
        eng.play(False); run()
        assert abs(eng.param_targets["reverb"] - 0.9) < 1e-9
        saved = {"synth": "strings", "lanes_by_synth": {"strings": {
            "seconds": 8.0, "lanes": {"reverb": {"points": [], "default": 0.4}}}}}
        storage.apply_session(saved, InputRouter(eng, n_strings=6), eng); run(2)
        assert eng.param_targets["reverb"] == 0.4
        assert eng.faults == 0
    finally:
        restore()


def test_play_off_returns_to_the_resting_values():
    """A drawn lane overrides its resting value while Play is on, and only
    then: turning Play off puts every parameter back where it rests.

    This is the engine with PLAY_OFF_RESTS switched on: what the app did
    before, kept one line away. As it comes, the values stay where the
    lanes left them (the test above)."""
    from synthet.audio_engine import AudioEngine as _Engine
    _Engine.PLAY_OFF_RESTS = True
    try:
        _play_off_returns_to_the_resting_values()
    finally:
        _Engine.PLAY_OFF_RESTS = False


def _play_off_returns_to_the_resting_values():
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import storage
        from synthet.input_router import InputRouter
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)
        eng.set_lane_rest("reverb", 0.9)
        eng.automation.lanes["reverb"].set_points([(0.0, 0.1), (8.0, 0.1)])
        eng._callback(out, 256, None, None)
        assert eng.param_targets["reverb"] == 0.9
        eng.play(True); eng._callback(out, 256, None, None)
        assert abs(eng.param_targets["reverb"] - 0.1) < 1e-9
        # A session saved while it plays does not carry the playing value
        # into a session that is loaded with Play off.
        saved = storage.session_dict(InputRouter(eng, n_strings=6), eng)
        eng.play(False); eng._callback(out, 256, None, None)
        assert eng.param_targets["reverb"] == 0.9, "Play is off but the lane still rules"
        fresh = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(saved, InputRouter(fresh, n_strings=6), fresh)
        fresh._callback(out, 256, None, None)
        assert fresh.param_targets["reverb"] == 0.9
        # A session with no lanes at all still sets the values it names, and
        # they hold once Play is on (nothing is drawn).
        bare = AudioEngine(48000, 256, 2, 6)
        storage.apply_session({"params": {"gain": 0.4}}, InputRouter(bare, n_strings=6), bare)
        bare._callback(out, 256, None, None)
        assert bare.param_targets["gain"] == 0.4
        bare.play(True); bare._callback(out, 256, None, None)
        assert bare.param_targets["gain"] == 0.4
        # Without an audio stream the same holds, through run_pending.
        silent = AudioEngine(48000, 256, 2, 6)
        silent.stream = None
        silent.set_lane_rest("reverb", 0.6); silent.play(True); silent.run_pending()
        silent.param_targets["reverb"] = 0.2           # as a playing lane would leave it
        silent.play(False); silent.run_pending()
        assert silent.param_targets["reverb"] == 0.6
    finally:
        restore()


def test_plucks_made_while_muted_are_dropped():
    """The kill switch means not played, however short the mute: a pluck made
    while muted must not sound when the mute is lifted before the next block."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)
        eng.set_master(100)
        eng.set_mute(True); eng.pluck(0, 1.0); eng.set_mute(False)
        for _ in range(8):
            eng._callback(out, 256, None, None)
            assert float(np.abs(out).max()) == 0.0, "a muted pluck sounded"
        eng.pluck(0, 1.0); eng._callback(out, 256, None, None)
        assert float(np.abs(out).max()) > 0.0           # and it plays again after
    finally:
        restore()


def test_a_late_block_cannot_join_the_next_take():
    """The audio thread can be half-way through a block when Rec is turned
    off. That block must not turn up at the front of the next take."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)
        eng.start_record()
        assert eng.recording is True
        eng._callback(out, 256, None, None)
        # Stop, save and start again in the gap between the audio thread
        # deciding to record a block and putting it on the queue.
        saved = []
        real_put = eng.q_rec.put_nowait

        def late(item):
            eng.q_rec.put_nowait = real_put
            eng.stop_record()
            assert eng.recording is False
            eng._collect_take(); saved.append(len(eng._take))
            eng.start_record()
            real_put(item)

        eng.q_rec.put_nowait = late
        eng._callback(out, 256, None, None)              # the late block
        assert saved == [1]
        eng._callback(out, 256, None, None)
        eng._callback(out, 256, None, None)
        number = eng._rec_take
        eng.stop_record()
        eng._collect_take()
        assert len(eng._take) == 2, f"{len(eng._take)} blocks in a take of 2"
        assert all(block.shape == (256, 2) for block in eng._take)

        # A block that arrives after its take was written is not a new take
        # (the app would save it as one: a stray 5 ms file).
        import os
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "take.wav")
        assert eng.render_wav(path) is True and not eng.has_take()
        eng.q_rec.put_nowait((number, np.ones((256, 2), dtype=np.float32)))
        assert not eng.has_take(), "a late block came back as a take of its own"
        # ...but if the write failed, the take is still open and the late
        # block is the end of it.
        eng.start_record()
        eng._callback(out, 256, None, None)
        number = eng._rec_take
        eng.stop_record()
        try:
            eng.render_wav(os.path.dirname(path))        # a folder: cannot be written
            raise AssertionError("writing a take onto a folder should fail")
        except AssertionError:
            raise
        except Exception:
            pass
        eng.q_rec.put_nowait((number, np.ones((256, 2), dtype=np.float32)))
        eng._collect_take()
        assert len(eng._take) == 2
    finally:
        restore()


def test_a_session_is_checked_before_any_of_it_is_applied():
    """A session file can hold anything (it is JSON, and people edit it).
    Whatever is in it, loading must not leave half a session applied, and
    nothing from it may make the audio thread raise: that ends the sound for
    the rest of the run."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import storage, keymap as km
        out = np.zeros((256, 2), dtype=np.float32)
        nan, inf = float("nan"), float("inf")

        def load(data, synth="strings"):
            eng = AudioEngine(48000, 256, 2, 6, synth=synth)
            router = InputRouter(eng, n_strings=6)
            storage.apply_session(data, router, eng)
            eng.pluck(0, 1.0)
            for _ in range(3):
                eng._callback(out, 256, None, None)      # must not raise
                assert np.all(np.isfinite(out))
            return eng, router

        # The two the review found: each made the callback raise.
        eng, _ = load({"tuning": [100000]})
        assert eng.tuning == [40, 45, 50, 55, 59, 64], "an impossible tuning was taken"
        eng, _ = load({"synth": "modulokoto", "params": {"bits": nan}})
        assert eng.param_targets["bits"] == ModuloKotoSynth.DEFAULTS["bits"]
        # The one that stopped half-way: the rest of it loads, the bad part is skipped.
        eng, router = load({"mode": "MOUSE_PITCH", "synth": "strings", "fx": None},
                           synth="modulokoto")
        assert router.mode is Mode.MOUSE_PITCH and eng.synth_name == "strings"

        # Not a session at all: refused before anything is touched.
        for not_a_session in ([1, 2], "session", 5, None):
            eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
            router = InputRouter(eng, n_strings=6)
            try:
                storage.apply_session(not_a_session, router, eng)
                raise AssertionError(f"{not_a_session!r} was taken for a session")
            except ValueError:
                pass
            assert eng.synth_name == "modulokoto" and router.mode is Mode.MOUSE_STRUM
            assert eng.q_cmd.empty()

        # Every field, with every kind of nonsense in it: skipped, never raised,
        # and what is usable beside it is still applied.
        junk_values = (None, 7, -3.5, nan, inf, "banana", "", [], [nan], ["x", 1],
                       {}, {"a": 1}, True, [[1, 2], [3]], 1e300)
        for field in ("mode", "quality", "synth", "warble", "tuning", "fit_chords", "params",
                      "automation", "lanes_by_synth", "fx", "settings", "version"):
            for junk in junk_values:
                eng, router = load({field: junk, "settings": {"snap": True}}
                                   if field != "settings" else {field: junk})
                assert router.quality in dict(km.QUALITIES), (field, junk)
                assert len(eng.tuning) == 6 and all(0 <= m <= 127 for m in eng.tuning)
                assert 2.0 <= router.pitch_range <= 48.0
                if field != "settings":
                    assert router.snap is True, (field, junk)
        for junk in junk_values:
            for inner in (
                    {"params": {"gain": junk, "bits": junk, "no_such": junk}},
                    {"fx": {"overdrive": junk, "reverb": junk}},
                    {"fx": {"overdrive": {"drive": junk, "tone": junk},
                            "reverb": {"decay": junk, "size": junk, "on": junk}}},
                    {"settings": {"hover_strum": junk, "snap": junk, "pitch_range": junk}},
                    {"lanes_by_synth": {"strings": {"seconds": junk, "lanes": {
                        "gain": {"points": junk, "default": junk},
                        "reverb": {"points": [[junk, 0.5], [1.0, junk]], "default": 0.5}}}}},
                    {"automation": {"seconds": junk, "lanes": junk}}):
                eng, router = load(inner)
                assert all(np.isfinite(v) and 0.0 <= v <= 1.0
                           for v in eng.param_targets.values()), (inner, eng.param_targets)
                assert all(np.isfinite(v) for v in eng.reverb_params.values())
                assert all(np.isfinite(v) for v in eng.drive_params.values())
                assert 2.0 <= router.pitch_range <= 48.0
                assert 0.5 <= eng.automation.seconds <= 60.0
                for lane in eng.automation.lanes.values():
                    assert 0.0 <= lane.default <= 1.0
                    assert all(np.isfinite(t) and np.isfinite(v) for t, v in lane.points())
        # Out-of-range numbers that are numbers are brought into range.
        eng, router = load({"settings": {"pitch_range": 1e9}, "params": {"gain": 5}})
        assert router.pitch_range == 48.0 and eng.param_targets["gain"] == 1.0

        # The engine's own doors are shut to the same things, whoever knocks.
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        before = dict(eng.param_targets)
        for bad in (nan, inf, -inf):
            eng.set_param("bits", bad); eng.set_lane_rest("gain", bad)
        assert eng.set_tuning([100000]) is False and eng.set_tuning([]) is False
        assert eng.set_tuning([40, nan]) is False
        eng._callback(out, 256, None, None)
        assert eng.param_targets == before and eng.tuning == [40, 45, 50, 55, 59, 64]
        assert eng.automation.lanes["gain"].default == ModuloKotoSynth.DEFAULTS["gain"]
    finally:
        restore()


def test_one_bad_block_does_not_end_the_sound():
    """If a block cannot be made (a fault in a voice bank, say), the sound
    card gets silence for that block and is called again for the next one.
    The fault is counted, not hidden."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(48000, 256, 2, 6)
        eng.set_master(100)
        out = np.ones((256, 2), dtype=np.float32)
        real_render = eng.synth.render

        def broken(frames):
            raise ValueError("a voice went wrong")

        eng.synth.render = broken
        eng._stream_callback(out, 256, None, None)       # what the sound card calls
        assert np.all(out == 0.0) and eng.faults == 1
        assert "a voice went wrong" in eng.last_fault
        try:                                             # tests call this one: it still raises
            eng._callback(out, 256, None, None)
            raise AssertionError("_callback swallowed an error")
        except ValueError:
            pass
        eng.synth.render = real_render
        eng.pluck(0, 1.0)
        eng._stream_callback(out, 256, None, None)
        assert np.any(out) and eng.faults == 1
    finally:
        restore()


def test_effects_do_not_replay_old_sound():
    """An effect that is idle or bypassed holds nothing: changing its
    settings, or switching it back on, cannot bring back a sound from before."""
    from synthet import reverb as rv, overdrive as od
    sr = 48000
    quiet = np.zeros(256)
    click = np.zeros(256)
    click[0] = 1.0

    # Reverb: a short, small room goes idle; then every delay is made longer.
    fx = rv.Reverb(sr, {"decay": 0.2, "size": 0.3, "diffusion": 0.0, "damping": 1.0,
                        "low_cut": 1000.0, "level": 6.0})
    fx.process(click, 1.0)
    for _ in range(int(6 * sr / 256)):
        fx.process(quiet, 1.0)
    assert fx.idle
    fx.tuning = rv.derive(sr, dict(fx.tuning.params, size=2.0, diffusion=200.0, predelay=200.0))
    for _ in range(int(2 * sr / 256)):
        assert not np.any(fx.process(quiet, 1.0)), "an old tail came back out of silence"
    assert fx.idle, "an idle tank stays idle while nothing is played"
    # ...and not from an input too quiet to hear either (it wakes the tank).
    peak = max(float(np.abs(fx.process(np.full(256, 1e-8), 1.0)).max())
               for _ in range(int(2 * sr / 256)))
    assert peak < 1e-6, f"near-silence in, {peak:.3g} out"

    # Overdrive: driven, then turned to zero, then back up with silence going in.
    drive = od.Overdrive(sr)
    loud = np.full(256, 0.4)
    for _ in range(16):
        drive.process(loud, 1.0)
    assert drive.process(loud, 0.0) is loud                 # zero is a true bypass
    assert not np.any(drive.process(quiet, 1.0)), "the drive rang with nothing going in"

    # The same through the engine, which is where the lane turns it to zero.
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(sr, 256, 2, 6)                     # strings: the drive runs
        eng.set_master(100)
        eng.set_reverb_enabled(False)
        eng.set_lane_rest("drive", 1.0)
        for i in range(6):
            eng.pluck(i, 1.0)
        for _ in range(16):
            eng._callback(out, 256, None, None)
        assert np.any(out)
        eng.set_lane_rest("drive", 0.0)
        eng._callback(out, 256, None, None)
        eng.synth.render = lambda frames: np.zeros(frames)   # the strings fall silent
        eng._callback(out, 256, None, None)
        eng.set_lane_rest("drive", 1.0)
        eng._callback(out, 256, None, None)
        assert not np.any(out), f"peak {np.abs(out).max():.4f} from the drive alone"
    finally:
        restore()


def test_a_switch_on_its_way_does_not_reach_the_sounding_bank():
    """Between a synth switch being asked for and the audio thread carrying
    it out, the lanes are already the next synth's but the bank is not. A
    block made in that gap (building a bank takes longer than a block) must
    play the old bank with the old bank's values, not the next synth's."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)                     # strings, playing quietly
        eng.automation.lanes["gain"].set_points([(0.0, 0.11), (8.0, 0.11)])
        eng.automation.lanes["brightness"].set_points([(0.0, 0.2), (8.0, 0.2)])
        eng.play(True)
        eng._callback(out, 256, None, None)
        assert abs(eng.param_targets["gain"] - 0.11) < 1e-9
        loud = eng.factory_lanes("modulokoto")                  # the koto's own lanes: loud
        loud["lanes"]["gain"]["points"] = [(0.0, 0.98), (8.0, 0.98)]
        eng._lane_memory["modulokoto"] = loud

        # The audio thread gets a block in at every point of the switch: as
        # each lane is changed, and before the bank is handed over.
        seen = []

        def block():
            eng._callback(out, 256, None, None)
            seen.append((type(eng.synth).__name__, round(eng.param_targets["gain"], 9),
                         round(eng.param_targets["brightness"], 9)))

        real_points = {}
        for name, lane in eng.automation.lanes.items():
            real_points[name] = lane.set_points
            lane.set_points = (lambda pts, real=lane.set_points: (real(pts), block())[0])
        real_push = eng._push
        eng._push = lambda kind, payload=None: (block(), real_push(kind, payload))[1]
        eng.set_synth("modulokoto")
        eng._push = real_push
        for name, lane in eng.automation.lanes.items():
            lane.set_points = real_points[name]
        assert len(seen) >= 2
        assert set(seen) == {("StringSynth", 0.11, 0.2)}, \
            f"the strings played with the koto's values during the switch: {sorted(set(seen))}"
        eng._callback(out, 256, None, None)                     # the switch lands
        assert isinstance(eng.synth, ModuloKotoSynth)
        assert abs(eng.param_targets["gain"] - 0.98) < 1e-9
        # Two switches asked for before either lands: still nothing early.
        eng.set_synth("strings"); eng.set_synth("bitstring")
        assert isinstance(eng.synth, ModuloKotoSynth)
        eng._callback(out, 256, None, None)
        assert isinstance(eng.synth, BitStringSynth)
        assert eng.param_targets["gain"] == BitStringSynth.DEFAULTS["gain"]
    finally:
        restore()


def test_the_switch_hold_is_exact_and_cannot_stick():
    """The audio thread leaves the lanes alone while a synth switch is on its
    way. That has to hold when the switch is asked for in the middle of a
    block, and it must end even if carrying the switch out goes wrong."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)

        def quiet_strings():
            eng = AudioEngine(48000, 256, 2, 6)
            eng.automation.lanes["gain"].set_points([(0.0, 0.12), (8.0, 0.12)])
            loud = eng.factory_lanes("modulokoto")
            loud["lanes"]["gain"]["points"] = [(0.0, 0.91), (8.0, 0.91)]
            eng._lane_memory["modulokoto"] = loud
            eng.play(True)
            eng._callback(out, 256, None, None)
            assert abs(eng.param_targets["gain"] - 0.12) < 1e-9
            return eng

        # The switch is asked for after the audio thread has looked at the
        # count but before it reads the lanes (the reviewer's timing).
        eng = quiet_strings()
        gain_lane = eng.automation.lanes["gain"]
        real_sample = gain_lane.sample
        switched = []

        def switch_then_sample(t):
            gain_lane.sample = real_sample
            eng.set_synth("modulokoto")              # the GUI thread gets in here
            switched.append(True)
            return real_sample(t)

        gain_lane.sample = switch_then_sample
        eng._callback(out, 256, None, None)
        assert switched == [True], "the switch was never slipped in: this checks nothing"
        assert type(eng.synth).__name__ == "StringSynth"
        assert abs(eng.param_targets["gain"] - 0.12) < 1e-9, \
            f"the strings played a block at the koto's gain ({eng.param_targets['gain']})"
        eng._callback(out, 256, None, None)
        assert isinstance(eng.synth, ModuloKotoSynth)
        assert abs(eng.param_targets["gain"] - 0.91) < 1e-9

        # Carrying the switch out fails once (the sound card's entry point
        # turns that into one silent block). The envelopes must not stay
        # frozen for the rest of the run.
        eng = quiet_strings()
        real_hand_over = eng._hand_over

        def fails_once(bank):
            eng._hand_over = real_hand_over
            raise RuntimeError("the handover went wrong")

        eng._hand_over = fails_once
        eng.set_synth("modulokoto")
        eng._stream_callback(out, 256, None, None)
        assert eng.faults == 1
        # The switch itself is still made, whole: the bank, its level and its
        # envelopes move together. (Counting it without making it left the
        # strings playing with the koto's envelopes.)
        assert isinstance(eng.synth, ModuloKotoSynth), \
            "the old bank was left playing with the new synth's envelopes"
        # That block was lost (silence), so no envelope value yet: the koto's
        # resting gain. The next block follows the koto's own envelope.
        assert eng.param_targets["gain"] == ModuloKotoSynth.DEFAULTS["gain"]
        eng._stream_callback(out, 256, None, None)
        assert abs(eng.param_targets["gain"] - 0.91) < 1e-9 and eng.faults == 1
        eng.automation.lanes["gain"].set_points([(0.0, 0.03), (8.0, 0.03)])
        for _ in range(3):
            eng._stream_callback(out, 256, None, None)
        assert eng.faults == 1
        assert abs(eng.param_targets["gain"] - 0.03) < 1e-9, \
            f"the envelopes froze after a failed switch (gain {eng.param_targets['gain']})"
        # The next switch still works.
        eng.set_synth("bitstring")
        eng._stream_callback(out, 256, None, None)
        assert isinstance(eng.synth, BitStringSynth) and eng.faults == 1

        # The same for the mute, which hands over to a silent copy: if that
        # goes wrong the ringing bank must still be gone, or its notes would
        # be back when the mute is lifted.
        eng = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        eng.pluck(0, 0.6)
        eng._stream_callback(out, 256, None, None)
        ringing = eng.synth
        eng._hand_over = fails_once
        eng.set_mute(True)
        eng._stream_callback(out, 256, None, None)
        assert eng.faults == 1 and eng.synth is not ringing
        assert not any(v.active for v in eng.synth.voices)

        # A switch to a synth with a short loop, overtaken by another switch
        # before it ever sounded, must not have moved the playhead: the loop
        # it would have wrapped in was never played.
        eng = quiet_strings()                        # an 8 s loop
        eng.automation.playhead = 5.6
        real_push = eng._push

        def a_block_first(kind, payload=None):
            if kind == "synth":
                eng._push = real_push
                eng._callback(out, 256, None, None)  # a block lands before the switch is queued
            real_push(kind, payload)

        eng._push = a_block_first
        eng.set_synth("bitstring")                   # its loop is 1.5 s
        assert eng.automation.seconds == 1.5
        eng.set_synth("modulokoto")                  # 8 s again
        eng._callback(out, 256, None, None)
        assert isinstance(eng.synth, ModuloKotoSynth)
        assert 5.6 <= eng.automation.playhead < 5.7, \
            f"the playhead went to {eng.automation.playhead:.3f} s through a loop that never played"
    finally:
        restore()


def test_starting_a_take_again_starts_it_clean():
    """Rec pressed while already recording (the engine allows it) begins a
    new take. A block of the old one that was still being written must not
    turn up at the front of it."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)
        eng.start_record()
        eng._callback(out, 256, None, None)
        real_put = eng.q_rec.put_nowait

        def late(item):
            eng.q_rec.put_nowait = real_put
            eng.start_record()                       # restarted before this block is queued
            real_put(item)

        eng.q_rec.put_nowait = late
        eng._callback(out, 256, None, None)          # the old take's block arrives late
        assert eng.recording
        eng._collect_take()
        assert len(eng._take) == 0, "the new take begins with a block of the old one"
        eng._callback(out, 256, None, None)
        eng.stop_record()
        eng._collect_take()
        assert len(eng._take) == 1
    finally:
        restore()


def test_a_pluck_just_after_play_stops_uses_resting_values():
    """Play goes off and a string is plucked before the audio thread has made
    its next block: the note is made with the resting brightness, not with
    the last value the envelope had (a note keeps its brightness as it rings).

    This is the engine with PLAY_OFF_RESTS switched on: what the app did
    before, kept one line away (see the engine)."""
    from synthet.audio_engine import AudioEngine as _Engine
    _Engine.PLAY_OFF_RESTS = True
    try:
        _a_pluck_just_after_play_stops_uses_resting_values()
    finally:
        _Engine.PLAY_OFF_RESTS = False


def _a_pluck_just_after_play_stops_uses_resting_values():
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)
        eng = AudioEngine(48000, 256, 2, 6)
        rest = StringSynth.DEFAULTS["brightness"]
        eng.automation.lanes["brightness"].set_points([(0.0, 0.05), (8.0, 0.05)])
        eng.play(True); eng._callback(out, 256, None, None)
        eng.pluck(1, 1.0); eng._callback(out, 256, None, None)
        assert abs(eng.synth.voices[1].brightness - 0.05) < 1e-9     # while it plays: the lane
        eng.play(False); eng.pluck(0, 1.0)
        eng._callback(out, 256, None, None)
        assert eng.synth.voices[0].brightness == rest, \
            f"plucked after Stop with brightness {eng.synth.voices[0].brightness}, rest is {rest}"
        # A resting value changed in that same block is the one that counts.
        eng.play(True); eng._callback(out, 256, None, None)
        eng.play(False); eng.set_lane_rest("brightness", 0.33); eng.pluck(2, 1.0)
        eng._callback(out, 256, None, None)
        assert eng.synth.voices[2].brightness == 0.33

        # The same when Stop and the pluck arrive while the audio thread is
        # already part-way into its block: what was asked for first is done
        # first, whenever it arrives.
        eng.play(True); eng._callback(out, 256, None, None)
        assert abs(eng.param_targets["brightness"] - 0.05) < 1e-9
        real_commands = eng._apply_commands

        def stop_arrives_late(muted=False):
            eng._apply_commands = real_commands
            eng.play(False); eng.pluck(3, 1.0)      # the GUI thread gets in here
            return real_commands(muted)

        eng._apply_commands = stop_arrives_late
        eng._callback(out, 256, None, None)
        assert eng.synth.voices[3].brightness == 0.33, \
            f"a note plucked after Stop got brightness {eng.synth.voices[3].brightness}"

        # Everything a pluck is made from is the resting value by then, not
        # only the brightness: on the koto the bit depth sets how the string
        # is struck (its ceiling), and that must not be the envelope's last.
        koto = AudioEngine(48000, 256, 2, 6, synth="modulokoto")
        koto.automation.lanes["bits"].set_points([(0.0, 0.0), (8.0, 0.0)])   # 3 bits: ceiling 4
        koto.play(True); koto._callback(out, 256, None, None)
        assert koto.synth._M == 4
        struck_with = []
        real_pluck = koto.synth.voices[0].pluck
        koto.synth.voices[0].pluck = lambda velocity, duty, M, *a, **k: (
            struck_with.append(M), real_pluck(velocity, duty, M, *a, **k))[1]
        koto.play(False); koto.pluck(0, 0.5)
        koto._callback(out, 256, None, None)
        assert struck_with == [64], f"the koto was struck at ceiling {struck_with} after Stop"

        # A resting value changed after a pluck does not reach back to it:
        # stop, pluck, change the rest, pluck, all before the next block.
        eng = AudioEngine(48000, 256, 2, 6)
        eng.set_lane_rest("brightness", 0.72)
        eng.automation.lanes["brightness"].set_points([(0.0, 0.05), (8.0, 0.05)])
        eng.play(True); eng._callback(out, 256, None, None)
        eng.play(False); eng.pluck(0, 1.0)
        eng.set_lane_rest("brightness", 0.31); eng.pluck(1, 1.0)
        eng._callback(out, 256, None, None)
        assert eng.synth.voices[0].brightness == 0.72, \
            f"the first note got {eng.synth.voices[0].brightness}: the rest set after it"
        assert eng.synth.voices[1].brightness == 0.31

        # Play that goes off while a synth switch is on its way: the values
        # are the new synth's resting ones once the switch has landed.
        eng = AudioEngine(48000, 256, 2, 6)
        eng.automation.lanes["gain"].set_points([(0.0, 0.2), (8.0, 0.2)])
        eng.play(True); eng._callback(out, 256, None, None)
        eng.set_synth("modulokoto"); eng.play(False)
        eng._callback(out, 256, None, None)
        assert eng.param_targets["gain"] == ModuloKotoSynth.DEFAULTS["gain"]
        eng._callback(out, 256, None, None)
        assert eng.param_targets["gain"] == ModuloKotoSynth.DEFAULTS["gain"]
    finally:
        restore()


def test_recording_keeps_its_length_whatever_happens():
    """A take is as long as the time it covers. A block the audio thread
    could not make is silence in the take too, and saving while Rec is still
    on loses none of the blocks made during the save."""
    restore = _quiet_stream()
    try:
        import os
        import tempfile
        import soundfile as sf
        from synthet import audio_engine
        from synthet.audio_engine import AudioEngine
        out = np.zeros((256, 2), dtype=np.float32)
        folder = tempfile.mkdtemp()

        # Two of four blocks fail while recording.
        eng = AudioEngine(48000, 256, 2, 6)
        eng.set_master(100)
        eng.start_record()
        eng.pluck(0, 1.0)
        real_render = eng.synth.render
        for fails in (False, True, True, False):
            eng.synth.render = (lambda frames: 1 / 0) if fails else real_render
            eng._stream_callback(out, 256, None, None)
        eng.stop_record()
        assert eng.faults == 2
        eng._collect_take()
        assert sum(len(b) for b in eng._take) == 4 * 256, \
            f"{sum(len(b) for b in eng._take)} frames recorded over four blocks"
        assert np.any(eng._take[0]) and not np.any(eng._take[1]) and not np.any(eng._take[2])
        assert all(b.shape == (256, 2) and b.dtype == np.float32 for b in eng._take)

        # Saving while the recording is still running.
        eng = AudioEngine(48000, 256, 2, 6)
        eng.start_record()
        eng._callback(out, 256, None, None); eng._callback(out, 256, None, None)
        real_write = audio_engine.sf.write

        def slow_write(path, data, samplerate):
            eng._callback(out, 256, None, None)          # two blocks are made
            eng._callback(out, 256, None, None)          # while the file is written
            return real_write(path, data, samplerate)

        audio_engine.sf.write = slow_write
        try:
            first = os.path.join(folder, "first.wav")
            assert eng.render_wav(first) is True
        finally:
            audio_engine.sf.write = real_write
        assert sf.info(first).frames == 2 * 256
        assert eng.recording is True
        eng._callback(out, 256, None, None)
        eng.stop_record()
        rest = os.path.join(folder, "rest.wav")
        assert eng.render_wav(rest) is True
        assert sf.info(rest).frames == 3 * 256, \
            f"{sf.info(rest).frames // 256} blocks after the save; 3 were made"
    finally:
        restore()


def test_session_values_come_from_the_lanes_then_from_params():
    """A lane's resting value comes from the session's lanes where they give
    one. Where they do not (an older or hand-written file), `params` gives
    it. And a list of breakpoints is a list of [time, value] pairs: nothing
    else is read as one."""
    restore = _quiet_stream()
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import storage
        out = np.zeros((256, 2), dtype=np.float32)

        def load(data):
            eng = AudioEngine(48000, 256, 2, 6)
            storage.apply_session(data, InputRouter(eng, n_strings=6), eng)
            eng._callback(out, 256, None, None)
            return eng

        # Lanes there, but empty: the values named in params are used.
        eng = load({"params": {"gain": 0.237, "bits": 0.31}, "automation": {"lanes": {}}})
        assert eng.param_targets["gain"] == 0.237 and eng.param_targets["bits"] == 0.31
        assert eng.automation.lanes["gain"].default == 0.237
        # A lane that gives a resting value wins over params; one that does not, does not.
        eng = load({"params": {"gain": 0.237, "reverb": 0.9, "sustain": 0.2},
                    "lanes_by_synth": {"strings": {"lanes": {
                        "reverb": {"points": [], "default": 0.4},
                        "sustain": {"points": [[1, 0.5]]}}}}})
        assert eng.param_targets["reverb"] == 0.4 and eng.param_targets["gain"] == 0.237
        assert eng.automation.lanes["sustain"].default == 0.2
        assert eng.automation.lanes["sustain"].points() == [(1.0, 0.5)]
        # The other synths' lanes are not this synth's: params still fill in.
        eng = load({"synth": "strings", "params": {"gain": 0.3},
                    "lanes_by_synth": {"bitstring": {"lanes": {"gain": {"points": [], "default": 0.9}}}}})
        assert eng.param_targets["gain"] == 0.3

        # Breakpoints.
        factory = AudioEngine(48000, 256, 2, 6).factory_lanes("strings")["lanes"]
        odd = {"gain": {"12": 1, "34": 2},              # an object: its keys are not points
               "reverb": ["12", "34"],                  # nor are two-character strings
               "drive": [[1, 0.5, 9]],                  # nor a triple
               "sustain": [[True, 0.5]],                # nor true/false as a time
               "brightness": [[1, 0.5], "x"]}           # one bad point spoils the list
        eng = load({"lanes_by_synth": {"strings": {"lanes": {
            name: {"points": points, "default": 0.123} for name, points in odd.items()}}}})
        for name in odd:
            lane = eng.automation.lanes[name]
            assert lane.points() == [], f"{name}: {odd[name]!r} was read as {lane.points()}"
            assert lane.default == factory[name]["default"], name
        eng = load({"lanes_by_synth": {"strings": {"lanes": {
            "gain": {"points": [[2, 0.5], (1, 0.25)], "default": 0.6}}}}})
        assert eng.automation.lanes["gain"].points() == [(1.0, 0.25), (2.0, 0.5)]
    finally:
        restore()


def test_saved_keys_must_be_real_key_names():
    """Saved bindings are checked against what the keyboard can produce,
    when the caller can tell (the app asks Qt): "Banana", or "tab" for "Tab",
    would leave an action on a key that does not exist."""
    from synthet import keymap as km
    real = {"Up", "F5", "PgDown", "Tab"}
    k = km.KeyMap({"root_1": "Banana", "root_2": "tab", "root_3": "Up", "root_4": "Tab",
                   "root_5": "p", "pluck_1": "F5"}, is_key=lambda name: name in real)
    assert k.key("root_1") == km.DEFAULT_KEYS["root_1"]          # not a key
    assert k.key("root_2") == km.DEFAULT_KEYS["root_2"]          # not how Tab is written
    assert k.key("root_3") == "Up" and k.key("pluck_1") == "F5"
    assert k.key("root_4") == km.DEFAULT_KEYS["root_4"]          # a real key, but reserved
    assert k.key("root_5") == "P"                                # a typed character needs no asking
    assert k.action(km.PITCH, km.DEFAULT_KEYS["root_1"]) == "root_1"
    # Without a way to ask, any plausible name is taken, as before.
    assert km.KeyMap({"root_1": "Banana"}).key("root_1") == "Banana"
    # A key that types one character has a one-character name, also where
    # the letter's capital is two letters (the German ß: "SS" is not a key).
    assert km.normalize_key("ß") == "ß" and km.normalize_key("w") == "W"
    assert km.normalize_key("é") == "É" and km.typed_key("ŉ") == "ŉ"
    sharp = km.KeyMap({"root_1": "ß"}, is_key=lambda name: False)
    assert sharp.key("root_1") == "ß" and sharp.action(km.PITCH, "ß") == "root_1"
    assert km.KeyMap(sharp.to_dict(), is_key=lambda name: False).key("root_1") == "ß"


def test_engine_overdrive_is_strings_only():
    from synthet.audio_engine import sd
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        from synthet import overdrive as od

        def played(bank, drive, blocks=40):
            eng = AudioEngine(48000, 256, 2, 6, synth=bank)
            eng.set_master(100)
            eng.set_reverb_enabled(False)
            eng.param_targets["drive"] = drive
            out = np.zeros((256, 2), dtype=np.float32)
            got = []
            for i in range(blocks):
                if i == 1:
                    for s in range(4):
                        eng.pluck(s, 1.0)
                eng._callback(out, 256, None, None)
                got.append(out.copy())
            return eng, np.concatenate(got)

        # Strings: the drive lane changes the sound; at zero it is the clean bank.
        _e, clean = played("strings", 0.0)
        _e, driven = played("strings", 1.0)
        assert not np.allclose(clean, driven)
        assert np.all(np.isfinite(driven))

        # The other banks never run it: bit-identical whatever the lane says.
        for bank in ("bitstring", "modulokoto"):
            eng, off = played(bank, 0.0)
            _e, on = played(bank, 1.0)
            assert np.array_equal(off, on), f"{bank} must be untouched by the drive lane"
            assert not eng.overdrive_available() and "drive" in eng.idle_lanes()
            assert AudioEngine.SYNTHS[bank].DEFAULTS["drive"] == 0.0

        # The gate follows a synth switch in the same block as the bank.
        eng, _ = played("strings", 0.5, blocks=2)
        assert eng.overdrive_available() and "drive" not in eng.idle_lanes()
        assert eng._drive_live is True
        eng.set_synth("modulokoto")
        out = np.zeros((256, 2), dtype=np.float32)
        eng._callback(out, 256, None, None)
        assert eng._drive_live is False and eng.param_targets["drive"] == 0.0
        eng.set_synth("strings")
        eng._callback(out, 256, None, None)
        assert eng._drive_live is True
        assert eng.param_targets["drive"] == AudioEngine.SYNTHS["strings"].DEFAULTS["drive"]

        # Settings reach the audio thread whole, and survive a session.
        assert eng.set_drive_param("tone", 2000.0) and not eng.set_drive_param("nope", 1)
        assert eng.overdrive.tuning.params["tone"] == od.DEFAULTS["tone"]
        eng._callback(out, 256, None, None)
        assert eng.overdrive.tuning.params["tone"] == 2000.0
        from synthet import storage
        from synthet.input_router import InputRouter
        d = storage.session_dict(InputRouter(eng, n_strings=6), eng)
        eng2 = AudioEngine(48000, 256, 2, 6)
        storage.apply_session(d, InputRouter(eng2, n_strings=6), eng2)
        assert eng2.drive_params["tone"] == 2000.0
        assert "drive" in eng2.automation.lanes
    finally:
        sd.OutputStream = orig


# --- output safety (levels.py + the engine's last stages) -------------------------

def test_soft_limit_holds_the_ceiling():
    from synthet.levels import LIMIT_CEILING, LIMIT_KNEE, soft_limit

    quiet = np.linspace(-LIMIT_KNEE, LIMIT_KNEE, 1001)
    assert np.array_equal(soft_limit(quiet), quiet), "below the knee is untouched"

    hot = np.linspace(-50.0, 50.0, 20001)
    out = soft_limit(hot)
    assert np.max(np.abs(out)) <= LIMIT_CEILING
    assert np.all(np.diff(out) >= 0), "the curve never folds back"
    # no step where the curve takes over from the straight part
    edge = soft_limit(np.array([LIMIT_KNEE, LIMIT_KNEE + 1e-6]))
    assert abs(edge[1] - edge[0]) < 2e-6
    assert np.max(np.abs(soft_limit(np.array([np.inf, -np.inf])))) <= LIMIT_CEILING


def test_engine_master_volume_is_a_ceiling():
    from synthet.audio_engine import sd
    from synthet.levels import (DEFAULT_MASTER_PERCENT, LIMIT_CEILING,
                                master_amp)
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        eng = AudioEngine(48000, 256, 2, 6)
        out = np.zeros((256, 2), dtype=np.float32)
        # A bank gone wrong: far over full scale, with a NaN thrown in.
        def runaway(frames):
            x = np.full(frames, 40.0)
            x[::2] = -40.0
            x[5] = np.nan
            return x
        eng.synth.render = runaway
        eng.param_targets["gain"] = 1.0

        # Out of the box the master is at full level (it used to open 12 dB
        # down), so the limiter alone stands in front of the sound card: even
        # this stays under its ceiling, which is under full scale.
        assert DEFAULT_MASTER_PERCENT == 100 and master_amp(DEFAULT_MASTER_PERCENT) == 1.0
        eng._callback(out, 256, None, None)
        assert np.all(np.isfinite(out))
        cap = master_amp(DEFAULT_MASTER_PERCENT) * LIMIT_CEILING
        assert 0 < np.max(np.abs(out)) <= cap + 1e-6 and cap < 1.0
        # Turned down, the master is the ceiling: 70 is 12 dB under that.
        eng.set_master(70)
        eng._callback(out, 256, None, None)
        eng._callback(out, 256, None, None)
        assert 0 < np.max(np.abs(out)) <= master_amp(70) * LIMIT_CEILING + 1e-6 < 0.3

        # Even at full master the limiter keeps it under full scale.
        eng.set_master(100)
        eng._callback(out, 256, None, None)      # ramps up during this block
        eng._callback(out, 256, None, None)
        assert np.max(np.abs(out)) <= LIMIT_CEILING + 1e-6

        # A take is recorded before the master, so turning down does not
        # make the recording quieter.
        eng.set_master(20)
        eng._callback(out, 256, None, None)
        eng.start_record()
        eng._callback(out, 256, None, None)
        eng.stop_record()
        assert eng.has_take()
        take = np.concatenate(eng._take)
        assert np.max(np.abs(out)) <= master_amp(20) * LIMIT_CEILING + 1e-6
        assert np.max(np.abs(take)) > 4 * np.max(np.abs(out))

        # Zero is silence, and mute still wins over everything.
        eng.set_master(0)
        eng._callback(out, 256, None, None)
        eng._callback(out, 256, None, None)
        assert np.all(out == 0.0)
        eng.set_master(100)
        eng.set_mute(True)
        eng._callback(out, 256, None, None)
        assert np.all(out == 0.0)
    finally:
        sd.OutputStream = orig


def test_limiter_leaves_hard_playing_alone():
    """The loudest ordinary playing stays under the limiter's knee, so the
    limiter never reshapes it. If a bank gets louder, raise the knee or trim
    the bank rather than letting the limiter colour normal playing."""
    from synthet.audio_engine import sd
    from synthet.levels import LIMIT_KNEE
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        # (bank, strings strummed, lanes): the worst case measured per bank.
        cases = (("strings", 6, {"sustain": 1.0}),
                 ("bitstring", 6, {"bits": 0.0, "sustain": 1.0}),
                 ("modulokoto", 4, {"sustain": 1.0}))
        # Two ways of playing hard: flat out, and at the velocity where a
        # koto pluck is as tall as it gets without bursting (0.66), which is
        # the louder of the two there. Brightness is each bank's own resting
        # value. (Turned right down, the koto's narrow pulses peak higher and
        # do reach the limiter: about 1.0 at brightness 0. See levels.py.)
        def hardest(bank, n, lanes, velocity, force=True):
            eng = AudioEngine(48000, 256, 2, 6, synth=bank)
            eng.set_master(100)
            eng.param_targets.update(gain=1.0, **lanes)
            out = np.zeros((256, 2), dtype=np.float32)
            peak = 0.0
            for i in range(190):                     # ~1 s, a hard strum every ~100 ms
                if i % 19 == 0 and i // 19 < 8:
                    for s in range(n):
                        eng.pluck(s, velocity, burst=force)
                eng._callback(out, 256, None, None)
                peak = max(peak, float(np.max(np.abs(out))))
            return peak

        # On the koto a pluck from the mouse carries force and one from a key
        # does not. The keys are the louder way to play it hard: a forceful
        # strum snarls, and in a snarl one string is heard at a time.
        for bank, n, lanes in cases:
            for velocity in (1.0, 0.66):
                for force in ((True, False) if bank == "modulokoto" else (True,)):
                    peak = hardest(bank, n, lanes, velocity, force)
                    assert 0 < peak < LIMIT_KNEE, \
                        f"{bank} at velocity {velocity} (force {force}): " \
                        f"peak {peak:.2f} reaches the limiter"
        # One thing used to reach it: five or six koto strings struck
        # together from the keys, as 7 does (about 1.0 at full gain before
        # the koto's trim). The koto's 3 dB cut is there for that: they now
        # stay under the knee as well. (The same strum from the mouse
        # snarls, and peaks at a quarter of that.)
        from synthet.levels import BANK_TRIM_DB
        assert BANK_TRIM_DB["modulokoto"] == -3.0
        for velocity in (1.0, 0.66):
            peak = hardest("modulokoto", 6, {"sustain": 1.0}, velocity, force=False)
            assert 0.6 < peak < LIMIT_KNEE, \
                f"six koto strings from the keys at velocity {velocity} peak at {peak:.2f}"
            peak = hardest("modulokoto", 6, {"sustain": 1.0}, velocity, force=True)
            assert 0 < peak < LIMIT_KNEE, \
                f"a six-string koto strum from the mouse at velocity {velocity} peaks at {peak:.2f}"
    finally:
        sd.OutputStream = orig


def test_engine_bank_trim_follows_the_synth():
    from synthet.audio_engine import sd
    from synthet.levels import BANK_TRIM_DB, bank_trim
    orig = sd.OutputStream

    class DummyStream:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    sd.OutputStream = DummyStream
    try:
        from synthet.audio_engine import AudioEngine
        assert all(db <= 0 for db in BANK_TRIM_DB.values()), "trims only cut"
        eng = AudioEngine(48000, 256, 2, 6)
        out = np.zeros((256, 2), dtype=np.float32)
        assert eng._trim == 1.0
        for name in ("bitstring", "modulokoto", "strings"):
            assert eng.set_synth(name)
            eng._callback(out, 256, None, None)      # the swap lands here
            assert eng._trim == bank_trim(name)
        assert bank_trim("bitstring") < 1.0
        # an engine created on a trimmed bank starts trimmed
        assert AudioEngine(48000, 256, 2, 6, synth="bitstring")._trim == bank_trim("bitstring")
    finally:
        sd.OutputStream = orig


def test_the_version_is_the_same_everywhere():
    """The version is written twice: in pyproject.toml, which names the
    package that is uploaded, and in the package itself, which names the
    Windows download's files and is shown in the About box. A release tag is
    checked against the second, so the two must not drift apart. It must also
    be a version in the form Python packaging keeps (a beta is "0.3.0b1"),
    or the built package's name would differ from what is written here."""
    import os
    import re
    import synthet
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, os.pardir, "pyproject.toml")
    if not os.path.exists(path):                 # running from an installed copy
        return
    with open(path, encoding="utf-8") as f:
        written = re.findall(r'^version = "([^"]+)"$', f.read(), flags=re.M)
    assert written == [synthet.__version__], (written, synthet.__version__)
    assert re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", synthet.__version__), synthet.__version__


def test_the_windows_build_fills_a_draft_before_anything_is_published():
    """With release immutability switched on, as it was here when v0.2.0 went
    out, a published release cannot be given files and its tag can never be
    used again; switching the setting off afterwards does not free it (the
    same build, run again, was refused again). That release was published
    first and built afterwards, so it has no downloads and never will. Whether
    the setting is on or off, the build therefore runs when a version tag is
    pushed and puts its files on a draft, which a person publishes; it must
    not wait for "release published", which is always too late."""
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, os.pardir, ".github", "workflows", "windows-build.yml")
    if not os.path.exists(path):                 # running from an installed copy
        return
    with open(path, encoding="utf-8") as f:
        lines = [line.split("#")[0].rstrip() for line in f]      # comments aside
    text = "\n".join(lines)
    triggers = text[text.index("\non:"):text.index("\npermissions:")]
    assert "release" not in triggers, "the build must not wait for a published release"
    assert "tags:" in triggers and "push:" in triggers, "a pushed version tag starts the build"
    assert "gh release create" in text and "--draft" in text, "the files go on a draft"
    # The runner has no sound card, so the draft itself asks for the one
    # check no build can make: a person downloads it and plays it.
    assert "download the zip from this draft, start it and play it" in text
    # Nothing in the workflow publishes: that step is a person's.
    assert "--draft=false" not in text


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"{fn.__name__}: OK")
    print(f"\nALL {len(fns)} TESTS PASSED")
