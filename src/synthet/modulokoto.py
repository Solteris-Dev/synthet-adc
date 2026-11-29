# modulokoto.py
"""The Modulo Koto (MK-6) — a koto strung with two's-complement integers.

A physical model of an instrument that cannot exist. Where `bitstring` quantises
a string's displacement, the Modulo Koto goes further: *integer arithmetic is
its physics*. Its laws (each impossible, each the direct cause of a sound
native to chip hardware):

* **Quantised matter** — displacement occupies 2^B discrete levels; the space
  between levels does not exist. Waves are staircases: pulse-flavoured spectra
  with quantisation buzz that grows *relative* to the note as it decays, so
  tails get grittier instead of smoother.
* **Ring-shaped displacement space** — pushing the string past +max does not
  clip it, it *wraps* to −max (integer overflow as a law of nature). This is
  the **burst**: a forceful pluck (velocity ≥ 2/3, where a pluck's height
  reaches the ceiling) on a string that is still ringing piles the new wave
  on the old one and wraps the sum, and for a moment the note is a tangle of
  folded polarity flips. The moment is short and grows with the force (15 ms
  just over the threshold, 75 ms flat out); then the string is the clean
  note. Across a run of forceful plucks the folds pile on one another as
  they always did, so no two bursts are alike. Softer plucks are clean: the
  new note takes the old one's place, at a height that follows the velocity,
  and the run is over. (Before, every pluck piled up, so the wrap fired from
  medium strums and left the level jumping about; and a hard pluck on a
  silent string, having nothing to fold against, only came out quieter.)
* **Arithmetic friction only** — the string is thermodynamically lossless; the
  sole decay mechanism is truncation-toward-zero at the bridge, and the bridge
  is a *narrow gate*: each pass it truncates only one cell in K (K set by
  sustain) while every other cell rounds to the nearest rung. Decay is
  terraced and depends on the digit content of the wave, not its energy: two
  identical notes decay slightly differently. At sustain = 1 the gate closes
  entirely and rounding freezes the wave into an immortal drone.
* **The existence threshold** — motion smaller than one quantum is not small,
  it is *nonexistent*. A string whose whole block stays ≤ 1 quantum is deleted:
  notes end with a chip-style hard gate, never a fade.
* **Gridded space, slow world clock** — the string is exactly L integer cells
  long and its wave equation ticks at sr/H; between ticks the pickup holds the
  last value (zero-order hold). Pitch is locked to f = sr/(H·(L+0.5)) — the
  exact NES-APU period-register grid, machine temperament included — bends
  zipper in integer steps, and ZOH imaging sprinkles alias shimmer on high notes.
* **Single-wire pickup** — all six strings share one output wire, and a
  forceful pluck makes them take turns on it, 32 samples each: the **snarl**.
  The chord thins into a harsh hardware arpeggio and then opens out again.
  It answers to the force of a pluck, lasts longer the harder the pluck up
  to a limit, and never starts from soft playing, keys or clicks; the snarl
  key holds it on by hand (see `SNARL_FROM`).
* **The lattice remembers** (ghost memory) — cells beyond the current length
  are never erased; re-fretting longer pulls ghosts of old notes into the loop.

DSP: a delay-line loop over a power-of-two ring buffer holding integer quanta
as float32 (exact below 2^24). Per world-clock tick:

    a = buf[w-L],  b = buf[w-L+1]
    u = (a + b) / 2
    v = trunc(u) if w mod K == 0 else rint(u)  # the narrow friction gate
    v = ((v + M) mod 2M) − M                   # two's-complement wrap, M = 2^(B−1)
    buf[w] = v;  output v/M held for H samples

Block-vectorised in chunks of ≤ L−1 ticks (gather → compute → scatter), which
is exactly the per-sample recurrence: within a chunk, tick i reads lags L and
L−1, so it could only see an intra-chunk write from tick i−L+1 ≥ 0 — impossible
while the chunk is shorter than L−1. `tests/test_core.py` verifies bit-exact
equality against a naive per-tick reference.
"""
from __future__ import annotations  # keeps `float | None` annotations 3.9-safe

import numpy as np

from .synth import STANDARD_TUNING, fret_chord, midi_to_hz

_P = 2048                  # ring size (power of two -> & masking)
_MASK = _P - 1
_SLOT = 32                 # multiplexer slot, samples (~93 Hz scan at 48k)

_lfsr_cache = None


def _lfsr_table():
    """The NES noise channel's 15-bit LFSR as a ±1 table (pick material)."""
    global _lfsr_cache
    if _lfsr_cache is None:
        reg, seq = 1, np.empty(32767, dtype=np.float32)
        for i in range(32767):
            bit = (reg ^ (reg >> 1)) & 1
            reg = (reg >> 1) | (bit << 14)
            seq[i] = 1.0 if reg & 1 else -1.0
        _lfsr_cache = seq
    return _lfsr_cache


def _wrap(v, M):
    """Two's-complement wrap onto [-M, M). In-place-friendly on float arrays."""
    return ((v + M) % (2 * M)) - M


class KotoVoice:
    """One integer string: delay loop + truncation friction + wrap law."""

    def __init__(self, samplerate=48000):
        self.sr = float(samplerate)
        self.buf = np.zeros(_P, dtype=np.float32)
        self.w = 0                  # monotonic write head (masked on use)
        self.L = 64                 # active length, integer cells
        self.L_target = 64
        self.glide_step = 1 << 30   # cells per block toward L_target
        self.H = 1                  # world-clock hold factor
        self.f0 = 220.0
        self.hold_val = np.float32(0.0)   # ZOH carry across block boundaries
        self.hold_left = 0
        self.active = False
        self.evaporating = False    # commanded quantum evaporation (mute)
        self._patience = 0          # existence-threshold gate counter
        self._gatephase = 0         # rotating friction-gate phase (see _ticks)
        # The burst (see pluck): a second lattice that lives under the old
        # piling-up law from the first forceful pluck until the next clean
        # one (`_burst_alive`), and is heard in place of this one for
        # `_burst_left` samples after each forceful pluck.
        self._burst = None
        self._burst_alive = False
        self._burst_left = 0
        # When a burst's time is up it is cut at the first sample where the
        # burst and the clean note agree in sign, so the cut is not a step
        # of its own. `_burst_grace` is how many samples it may run over
        # looking for one (a period); `_burst_was` the last burst sample
        # played.
        self._burst_grace = 0
        self._burst_was = np.float32(0.0)

    # -- pitch: the integer grid -------------------------------------------
    def set_f0(self, hz: float, glide: float = 0.0, block: int = 256):
        hz = float(min(max(hz, 24.0), 3000.0))
        H = 1 if hz <= 1200.0 else (2 if hz <= 2400.0 else 4)
        L_t = int(np.clip(round(self.sr / (H * hz) - 0.5), 4, _P - 8))
        self.f0 = hz
        if H != self.H:             # register change: retune atomically
            self.H = H
            self.hold_left = 0
        self.L_target = L_t
        if glide <= 0.0:
            self.glide_step = 1 << 30
        else:
            blocks = max(1.0, glide * self.sr / block)
            self.glide_step = max(1, int(np.ceil(abs(L_t - self.L) / blocks)))

    # -- excitation: a square (or LFSR-noise) wavefront -----------------------
    @staticmethod
    def _pick_wave(L: int, duty: float, material: str, noise_offset: int):
        """The wave a pluck writes, as +1 / -1 over the string's L cells."""
        if material == "noise":
            tbl = _lfsr_table()
            h = max(1, round(L / 48))              # clock-divided noise colour
            need = -(-L // h)
            o = noise_offset % (tbl.size - need)
            return np.repeat(tbl[o:o + need], h)[:L]
        k = int(np.clip(round(duty * L), 1, L - 1))
        wave = np.full(L, -1.0, dtype=np.float32)
        wave[:k] = 1.0
        return wave

    def excite(self, velocity: float, duty: float, M: int,
               material: str = "square", noise_offset: int = 0):
        """The raw law: add the pluck's wave to whatever the string holds and
        wrap the sum at the ceiling. `pluck` is what the instrument plays;
        it uses this piling-up only for the burst."""
        A = float(round(np.clip(velocity, 0.0, 1.0) * 1.5 * M))
        if A < 1.0:
            return
        if not self.active:
            self.L = self.L_target    # a fresh pluck starts at the target fret
        L = self.L
        wave = self._pick_wave(L, duty, material, noise_offset)
        idx = (self.w - L + np.arange(L)) & _MASK
        # Additive mod-2^B write: velocity past the ceiling engages the wrap
        # law (the snarl); re-plucking a ringing string overflows likewise.
        self.buf[idx] = _wrap(self.buf[idx] + np.float32(A) * wave, M)
        self.active = True
        self.evaporating = False
        self._patience = 0

    def pluck(self, velocity: float, duty: float, M: int,
              material: str = "square", noise_offset: int = 0,
              forceful_from: "float | None" = None,
              burst_seconds: "tuple[float, float]" = (0.015, 0.075)):
        """A pluck as the instrument plays it.

        The note: the pluck's wave takes the place of whatever the string
        held, at a height that follows the velocity (velocity x 1.5 x M) and
        stops just under the ceiling. So the same pluck always gives the same
        note, and a harder one is louder until it cannot be.

        The burst: a pluck at `forceful_from` or above also goes into a
        second lattice under the old law: its wave is piled on what that
        lattice holds and the sum wrapped at the ceiling. That lattice starts
        as a copy of this string and then lives on, so across a run of
        forceful plucks it is, cell for cell, the string the old law made:
        folds upon folds, different every time. It is heard in this string's
        place for a time that grows with the force, from burst_seconds[0]
        just over the threshold to burst_seconds[1] flat out. Meanwhile this
        string, the clean note, runs on unheard; when the time is up it is
        what sounds. The next clean pluck ends the run and the second lattice
        with it.

        A forceful pluck on a silent string has nothing to fold against, so
        it is heard as the loudest clean note (the second lattice starts
        all the same, for the plucks that follow). `forceful_from=None`
        means this pluck never bursts (a key press carries no force)."""
        velocity = float(np.clip(velocity, 0.0, 1.0))
        height = float(min(round(velocity * 1.5 * M), M - 1))
        if height < 1.0:
            return
        ringing = self.active
        if not ringing:
            self.L = self.L_target    # a fresh pluck starts at the target fret
        L = self.L
        wave = self._pick_wave(L, duty, material, noise_offset)
        idx = (self.w - L + np.arange(L)) & _MASK
        forceful = forceful_from is not None and velocity >= forceful_from
        self._burst_left = 0
        self._burst_grace = 0
        if not forceful:
            self._burst_alive = False
        else:
            if self._burst is None:
                self._burst = KotoVoice(self.sr)
            burst = self._burst
            if not (ringing and self._burst_alive):
                burst.buf[:] = self.buf   # this string as it is (silent, or a clean note)
                burst.hold_val = self.hold_val
            burst.w, burst.L = self.w, L
            piled = np.float32(round(velocity * 1.5 * M)) * wave
            burst.buf[idx] = _wrap(burst.buf[idx] + piled, M)
            self._burst_alive = True
            if ringing:
                shortest, longest = burst_seconds
                force = (velocity - forceful_from) / max(1e-9, 1.0 - forceful_from)
                self._burst_left = int(round(
                    (shortest + (longest - shortest) * force) * self.sr))
                self._burst_grace = L * self.H        # one period

        self.buf[idx] = np.float32(height) * wave
        self.active = True
        self.evaporating = False
        self._patience = 0

    def damp(self):
        """Commanded quantum evaporation: strip one quantum per block — a
        terraced NES-style release staircase ending in the existence gate.
        A burst ends, and its lattice with it: what is choked is the note."""
        self.evaporating = True
        self._burst_alive = False
        self._burst_left = 0
        self._burst_grace = 0

    # -- the world-clock loop -----------------------------------------------
    def _ticks(self, n: int, K: int, M: int, phase: int = 0) -> np.ndarray:
        """Run n world-clock ticks, chunk-vectorised (chunk ≤ L−1: exact).

        K is the friction gate: the cell written at tick w is truncated toward
        zero when (w + phase) mod K == 0, rounded to the nearest rung
        otherwise. K = 0 means the gate is closed (pure rounding: the
        immortal-drone law). The caller rotates `phase` each block: with a
        fixed phase, L and K can share a factor that parks the gate on a
        subset of cells forever, letting a wave hide on the ungated cells and
        ring immortally when it should decay."""
        out = np.empty(n, dtype=np.float32)
        done = 0
        half = np.float32(0.5)
        while done < n:
            C = min(n - done, self.L - 1)
            off = np.arange(C)
            idx = (self.w - self.L + np.arange(C + 1)) & _MASK
            gth = self.buf[idx]
            u = (gth[:C] + gth[1:]) * half
            v = np.rint(u)
            if K:
                gate = ((self.w + off + phase) % K) == 0   # arithmetic friction
                np.copyto(v, np.trunc(u), where=gate)
            v += M
            np.mod(v, 2 * M, out=v)                      # the wrap law
            v -= M
            self.buf[(self.w + off) & _MASK] = v
            out[done:done + C] = v
            self.w += C
            done += C
        return out

    def render(self, frames: int, K: int, M: int) -> "np.ndarray | None":
        """Render `frames` output samples (quanta, caller normalises by M)."""
        if not self.active:
            return None

        # Glide: L steps toward L_target once per block — the zipper is law.
        if self.L != self.L_target:
            d = self.L_target - self.L
            step = min(abs(d), self.glide_step)
            self.L += step if d > 0 else -step
            # Growth pulls never-erased cells into the loop: ghost memory.

        if self.evaporating:
            idx = (self.w - self.L + np.arange(self.L)) & _MASK
            vals = self.buf[idx]
            self.buf[idx] = np.sign(vals) * np.maximum(np.abs(vals) - 1.0, 0.0)

        H = self.H
        alive = self._burst_alive            # the second lattice ticks along
        bursting = alive and (self._burst_left > 0 or self._burst_grace > 0)   # ...and is heard
        parts, burst_parts = [], []
        consumed = min(self.hold_left, frames)
        if consumed:
            parts.append(np.full(consumed, self.hold_val, dtype=np.float32))
            if alive:
                burst_parts.append(np.full(consumed, self._burst.hold_val, dtype=np.float32))
            self.hold_left -= consumed
        need = frames - consumed
        tv = None
        if need > 0:
            n_ticks = -(-need // H)
            if K:
                self._gatephase = (self._gatephase + 1) % K
            start = self.w
            tv = self._ticks(n_ticks, K, M, self._gatephase)
            rep = np.repeat(tv, H) if H > 1 else tv    # zero-order hold
            parts.append(rep[:need])
            extra = rep.size - need
            if extra > 0:
                self.hold_val = tv[-1]
                self.hold_left = extra
            if alive:
                # The burst lattice takes the same ticks, under the same laws,
                # at the same length: only what it holds is different.
                burst = self._burst
                burst.w, burst.L = start, self.L
                btv = burst._ticks(n_ticks, K, M, self._gatephase)
                brep = np.repeat(btv, H) if H > 1 else btv
                burst_parts.append(brep[:need])
                if extra > 0:
                    burst.hold_val = btv[-1]
        out = parts[0] if len(parts) == 1 else np.concatenate(parts)
        if bursting:
            # The burst is heard in the note's place until its time is up.
            heard = burst_parts[0] if len(burst_parts) == 1 else np.concatenate(burst_parts)
            n = min(frames, self._burst_left)
            self._burst_left -= n
            if n < frames:
                # Time is up within this block. Both waves are flat most of
                # the time, so cutting at a fixed sample could put a full-
                # height step where neither has one: a click. Cut instead at
                # the first sample whose clean value has the sign of the
                # burst sample before it. If a period goes by without one
                # (two waves exactly opposed), cut anyway.
                room = min(frames - n, self._burst_grace)
                if room > 0:
                    before = np.empty(room, dtype=np.float32)
                    before[0] = heard[n - 1] if n else self._burst_was
                    before[1:] = heard[n:n + room - 1]
                    after = out[n:n + room]
                    agree = np.flatnonzero((before * after > 0) | (before == after))
                    if agree.size:
                        n += int(agree[0])
                        self._burst_grace = 0
                    else:
                        n += room
                        self._burst_grace -= room
            if n:
                out = out.copy()      # `out` may be a view of tv, read below
                out[:n] = heard[:n]
                self._burst_was = heard[n - 1]

        # The existence threshold: sub-quantum motion is nonexistence. A block
        # sees at most frames/H of the string, so a long string needs enough
        # consecutive quiet blocks to cover a full loop traversal before its
        # silence proves it is dead rather than merely sparse.
        if tv is not None:
            if float(np.max(np.abs(tv))) <= 1.0:
                self._patience += 1
                needed = (self.L * H) // frames + 2
                if self._patience >= needed:
                    idx = (self.w - self.L + np.arange(self.L)) & _MASK
                    self.buf[idx] = 0.0        # delete ONLY the active window:
                    self.active = False        # ghosts beyond L survive
                    self.evaporating = False
                    self.hold_left = 0
                    self._burst_alive = False
                    self._burst_left = 0
                    self._burst_grace = 0
            else:
                self._patience = 0
        return out


class ModuloKotoSynth:
    """Six integer strings sharing one multiplexed pickup. Drop-in voice bank:
    same interface as `synth.StringSynth` / `bitstring.BitStringSynth`."""

    # Sane resting values for the automation lanes (0..1). Dry (reverb muddies
    # the chip character), ~7-bit lattice, sustain 0.4 -> friction gate K=4 so
    # notes ring plucky instead of drone-immortal. The snarl lane rests a
    # quarter of the way up, by the player's ear (2026-11-28): a snarl then
    # lasts half as long as SNARL_SECONDS says (see SNARL_LANE_REST).
    DEFAULTS = {"gain": 0.80, "brightness": 0.65, "reverb": 0.10,
                "drive": 0.0, "bits": 0.80, "sustain": 0.40, "snarl": 0.25}

    # The burst (see KotoVoice.pluck). These two are the feel of it, and are
    # meant to be tuned by ear.
    # A pluck at this velocity or above is forceful. 2/3 is where a pluck's
    # height reaches the ceiling, so below it a harder pluck is a louder
    # note, and from it up the extra force goes into the burst. From the
    # mouse or pen, velocity is the strum's speed: 2/3 is four times the
    # surface's diagonal per second. Raise it and a burst takes a harder
    # strum.
    BURST_FROM = 2.0 / 3.0
    # How long a burst lasts, in seconds: just over the threshold, and flat
    # out. In between it grows evenly with the force. (Half of what it was
    # at first, by the player's ear, 2026-11-28: "might revisit".)
    BURST_SECONDS = (0.015, 0.075)

    # The snarl: the strings share one pickup wire, and a forceful pluck
    # makes them take turns on it, so that only one string is heard at a
    # time. The sound thins and turns harsh, and then opens back into the
    # chord. Two things start it, and nothing else does:
    #
    # * The force of a pluck. A pluck at SNARL_FROM or above starts one, for
    #   a time that grows with the force from SNARL_SECONDS[0] at the
    #   threshold to SNARL_SECONDS[1] flat out. That longest time is also
    #   the limit of any one snarl, counted from its start: a harder pluck
    #   while it runs can lengthen it up to there and no further, so playing
    #   on hard does not keep it going. Once it is over, the next forceful
    #   pluck starts a new one. Softer plucks, and keys and clicks at any
    #   strength, never start one.
    # * The snarl key (see hold_snarl): it snarls for as long as the key is
    #   held, with no limit, whatever is being played.
    #
    # Either way it opens out over SNARL_FADE seconds at its end.
    #
    # Where a snarl reaches its limit while the playing goes on, it does not
    # open out on the clock, which would land anywhere in the rhythm: it
    # holds on for the next pluck and opens out on that, so the opening
    # falls on a note. "The playing goes on" means a pluck within the last
    # SNARL_WAIT seconds, and it holds on for at most SNARL_WAIT more; with
    # nobody playing it ends on time. The pluck it ends on, and those that
    # follow while it opens out, start nothing: a hard strum that ends a
    # snarl is heard whole, and the next one starts the next snarl.
    #
    # With snarl_by_hand on (Shift held, in the app) the first of the two is
    # switched off: nothing but the key snarls, however hard the playing.
    #
    # (It used to start whenever a fifth string was ringing, however softly
    # the notes were played, and last until strings died.)
    #
    # From the mouse, velocity is the strum's speed: all six strings crossed
    # in a tenth of a second is 0.45 and in 0.15 s it is 0.30; anything
    # slower than about 0.18 s sits at the floor, 0.25. The numbers are first
    # guesses, to be set by ear.
    SNARL_FROM = 0.4
    SNARL_SECONDS = (0.3, 1.75)
    SNARL_FADE = 0.15
    SNARL_WAIT = 0.5
    # The snarl lane (an envelope, like bits and sustain) stretches the two
    # times in SNARL_SECONDS: at this value they are as written, at 0 a
    # pluck's snarl has no length at all (none starts), and at 1 they are
    # 1 / SNARL_LANE_REST times as long (twice: 0.6 s to 3.5 s). The lane is
    # read when a pluck starts or lengthens a snarl, so a snarl keeps the
    # length it was given. SNARL_WAIT (how recent a pluck counts as playing
    # on, and how long a snarl holds on for the next one at its limit)
    # shrinks with the lane below this value and never grows above it. The
    # snarl key is not touched by any of it.
    SNARL_LANE_REST = 0.5

    def __init__(self, samplerate=48000, n=6, tuning=None):
        self.sr = samplerate
        self.n = n
        self.voices = [KotoVoice(samplerate) for _ in range(n)]
        self.base = list((tuning or STANDARD_TUNING)[:n])
        if len(self.base) < n:
            self.base += [self.base[-1] + 5] * (n - len(self.base))
        self.bend = 0.0

        # Normalised 0..1 performance params (driven by the automation lanes).
        self.brightness = 0.7      # pluck duty (pick position / hollowness)
        self.bits_f = 0.85         # bit depth B = 3 + round(5*bits): live —
                                   #   lowering it mid-note wrap-folds the wave
        self.sustain = 0.6         # friction gate width K = 2^(2+6·s);
                                   #   s ≥ 0.995 closes the gate (immortal)
        self.snarl_f = self.SNARL_LANE_REST    # how long a snarl lasts (the lane)
        # The snarl (see SNARL_FROM above). `flicker` is how deep it goes:
        # at 1 only the string whose turn it is is heard, at 0 there is no
        # snarl at all. `_shared_left` is how many samples are left of one
        # that a pluck started, and `_shared_cap` how many until that one
        # must be over. `_snarl_held` is the snarl key, and `_held_depth`
        # its part of the depth, which falls away after the key is let go.
        self.flicker = 1.0
        self._shared_left = 0
        self._shared_cap = 0
        self._snarl_held = False
        self._held_depth = 0.0
        # At its limit: `_wait_left` is how long it still holds on for a
        # pluck to end on (the limit itself is SNARL_WAIT before that runs
        # out), `_closing` that it is ending and can no longer be lengthened,
        # `_since_pluck` how long ago the last pluck was. `_by_hand`: only
        # the key snarls.
        self._wait_left = 0
        self._wait_span = int(self.SNARL_WAIT * self.sr)   # how long it was given to hold on
        self._closing = False
        self._since_pluck = 1 << 30
        self._by_hand = False
        self.snarl_depth = 0.0             # see render: for the window to show
        self.ringing = 0
        self.pick_material = "square"    # or "noise" (the LFSR pick)

        # Warble (grafted from bitstring): chord-quality arpeggio flicker.
        self.warble_on = False
        self.warble_rate = 16.0
        self.warble_intervals = [0, 4, 7]
        self._warble_samples = 0
        self._warble_idx = 0

        self._dc = 0.0             # output-side DC tracker (the lattice keeps
        self._slot0 = 0            #   its domain DC; only the wire is blocked)
        self._noise_off = 0
        # `open` is what each string is tuned to, `base` what it plays when
        # it is plucked (its open note, or where a chord frets it), `_held`
        # the note it is on now (see set_chord).
        self.open = list(self.base)
        self._held = list(self.base)
        self._apply_pitch(glide=0.0)

    # -- parameter mapping ----------------------------------------------------
    def set_params(self, brightness=None, bits=None, sustain=None, snarl=None):
        if brightness is not None:
            self.brightness = float(np.clip(brightness, 0.0, 1.0))
        if bits is not None:
            self.bits_f = float(np.clip(bits, 0.0, 1.0))
        if sustain is not None:
            self.sustain = float(np.clip(sustain, 0.0, 1.0))
        if snarl is not None:
            self.snarl_f = float(np.clip(snarl, 0.0, 1.0))

    @property
    def _snarl_stretch(self) -> float:
        """What the snarl lane makes of SNARL_SECONDS: 0 at the bottom of
        the lane, exactly 1 at its resting value, 2 at the top."""
        return self.snarl_f / self.SNARL_LANE_REST

    @property
    def _M(self) -> int:
        return 1 << (3 + int(round(5.0 * self.bits_f)) - 1)   # B in [3, 8]

    @property
    def _K(self) -> int:
        """The friction register (2 bits, like everything else here): gate
        spacing K ∈ {2, 4, 8, closed}. Measured decay at K=8 ranges ~3s (A4)
        to ~22s (A2) — longer strings ring longer, as strings do. Beyond K=8
        the rounding attractor heals the sparse truncation and notes go
        immortal, so K=0 (gate closed) is reserved for sustain ≥ 0.995."""
        s = self.sustain
        if s >= 0.995:
            return 0
        if s >= 0.75:
            return 8
        if s >= 0.25:
            return 4
        return 2

    @property
    def _duty(self) -> float:
        return 0.125 + 0.375 * self.brightness

    # -- pitch ------------------------------------------------------------------
    def _apply_pitch(self, glide: float = 0.02):
        off = (self.warble_intervals[self._warble_idx]
               if self.warble_on and self.warble_intervals else 0)
        for v, m in zip(self.voices, self._held):
            v.set_f0(midi_to_hz(m + self.bend + off), glide=glide)

    def _fret(self, notes, glide, ring_out):
        self.base = list(notes)[: self.n]
        for i, note in enumerate(self.base):
            if not (ring_out and self.voices[i].active):
                self._held[i] = note
        self._apply_pitch(glide)

    def set_tuning(self, midi_notes, glide: float = 0.0):
        """Tune the open strings. Any chord is let go of, and it takes
        effect at once, ringing strings included."""
        self.open = list(midi_notes)[: self.n]
        self._fret(self.open, glide, False)

    def set_chord(self, root_midi: int, quality: str = "maj", glide: float = 0.02,
                  ring_out: bool = False, fit: bool = False):
        """Fret a chord on the open tuning: the shape the chord has in
        standard tuning, held on these strings (see fret_chord). With
        `ring_out`, a string that is ringing keeps the note it has and takes
        its new one when it is next plucked; without, every string goes to
        its new note now (ringing ones bend into it). With `fit`, each
        string goes to the nearest note of the named chord instead of
        keeping the standard fingering (see fret_chord)."""
        self.warble_intervals = [0, 3, 7] if quality in ("min",) else [0, 4, 7]
        self._fret(fret_chord(self.open, root_midi, quality, fit), glide, ring_out)

    def open_strings(self, glide: float = 0.02, ring_out: bool = False):
        """Let go of the chord: every string back to its open note. With
        `ring_out`, as for a chord (see set_chord)."""
        self._fret(self.open, glide, ring_out)

    def set_bend(self, semitones: float, glide: float = 0.01):
        self.bend = float(semitones)
        self._apply_pitch(glide)          # bends zipper on the integer grid

    # -- warble -------------------------------------------------------------------
    def set_warble(self, on: bool, rate: float = None):
        self.warble_on = bool(on)
        if rate is not None:
            self.warble_rate = float(np.clip(rate, 1.0, 60.0))
        if not self.warble_on:
            self._warble_idx = 0
            self._apply_pitch(glide=0.0)

    def _advance_warble(self, frames: int):
        if not self.warble_on or not self.warble_intervals:
            return
        self._warble_samples += frames
        idx = int(self._warble_samples / self.sr * self.warble_rate) \
            % len(self.warble_intervals)
        if idx != self._warble_idx:
            self._warble_idx = idx
            self._apply_pitch(glide=0.0)  # hard integer re-fret: the flicker

    # -- articulation ------------------------------------------------------------------
    def pluck(self, string: int, velocity: float = 1.0,
              brightness: float | None = None, burst: bool = True,
              note: int | None = None):
        """Pluck a string. `burst=False` is a pluck that carries no force
        however hard its velocity says it was (a key press): it is always the
        clean note. See KotoVoice.pluck for what a burst is.

        With `note` (a MIDI key) the string sounds that note for this pluck,
        whatever it is tuned or fretted to; its own note is not changed, and
        the next pluck without one puts it back."""
        if not 0 <= string < self.n:
            return
        duty = (0.125 + 0.375 * float(np.clip(brightness, 0.0, 1.0))
                if brightness is not None else self._duty)
        if note is not None or (string < len(self.base)
                                and self._held[string] != self.base[string]):
            # A note of its own for this pluck; or it was ringing out an
            # older note and this pluck is its new one. Either way at its
            # new length from the first sample (the pluck writes the whole
            # string, so there is nothing to glide).
            self._held[string] = int(note) if note is not None else self.base[string]
            off = (self.warble_intervals[self._warble_idx]
                   if self.warble_on and self.warble_intervals else 0)
            voice = self.voices[string]
            voice.set_f0(midi_to_hz(self._held[string] + self.bend + off), glide=0.0)
            voice.L = voice.L_target
        self.voices[string].pluck(
            velocity, duty, self._M, self.pick_material, self._noise_off,
            forceful_from=self.BURST_FROM if burst else None,
            burst_seconds=self.BURST_SECONDS)
        self._noise_off += 4097
        # A snarl holding on at its limit ends on the first pluck after it.
        if 0 < self._wait_left <= self._wait_span:
            self._wait_left = 0
        self._since_pluck = 0
        # The snarl: this pluck's own force starts one, or lengthens the one
        # under way as far as that one may still run. Not one that is ending
        # at its limit, and not while only the key may snarl.
        velocity = float(np.clip(velocity, 0.0, 1.0))
        if burst and velocity >= self.SNARL_FROM and not self._closing and not self._by_hand:
            # As long as the snarl lane says at this moment (see SNARL_LANE_REST).
            stretch = self._snarl_stretch
            shortest, longest = (seconds * stretch for seconds in self.SNARL_SECONDS)
            force = (velocity - self.SNARL_FROM) / max(1e-9, 1.0 - self.SNARL_FROM)
            wanted = int(round((shortest + (longest - shortest) * force) * self.sr))
            if self._shared_left <= 0:                 # a new snarl
                self._shared_cap = int(round(longest * self.sr))
            self._shared_left = min(self._shared_cap, max(self._shared_left, wanted))

    def hold_snarl(self, on: bool):
        """The snarl key went down or came up. While it is down the strings
        snarl, for as long as it is held and whatever is being played; when
        it comes up the snarl opens out over SNARL_FADE seconds (unless one
        that a pluck started is still running its time)."""
        self._snarl_held = bool(on)
        if self._snarl_held:
            self._held_depth = 1.0

    def snarl_by_hand(self, on: bool):
        """Leave the snarl to the key alone (True), or let the force of a
        pluck start it again (False). Switched on while a pluck's snarl is
        running, that snarl opens out at once."""
        self._by_hand = bool(on)
        if self._by_hand and self._shared_left > 0:
            self._shared_left = min(self._shared_left, max(1, int(self.SNARL_FADE * self.sr)))
            self._wait_left = 0
            self._closing = True

    def release(self, string: int):
        """Let one string's note go (a MIDI key coming up): it evaporates,
        as in a choke. A snarl under way is left to the other strings."""
        if 0 <= string < self.n and self.voices[string].active:
            self.voices[string].damp()

    def damp_all(self):
        """Choke: commanded evaporation on every ringing string. A snarl
        that a pluck started ends with it: what is choked is the notes."""
        self._shared_left = 0
        self._wait_left = 0
        self._closing = False
        for v in self.voices:
            if v.active:
                v.damp()

    # -- render ---------------------------------------------------------------------------
    def render(self, frames: int) -> np.ndarray:
        self._advance_warble(frames)
        K, M = self._K, self._M
        outs, idxs = [], []
        for i, v in enumerate(self.voices):
            o = v.render(frames, K, M)
            if o is not None:
                outs.append(o * np.float32(1.0 / M))
                idxs.append(i)
        mix = np.zeros(frames, dtype=np.float32)
        # Time passes for the snarl whether or not anything is ringing.
        fade = max(1, int(self.SNARL_FADE * self.sr))
        wait = int(self.SNARL_WAIT * self.sr)
        shared, held = self._shared_left, self._held_depth
        # About to open out because it has reached its limit, with the
        # playing still going on: hold on for the next pluck instead.
        # (Below its resting value the snarl lane shrinks both "still going
        # on" and how long it holds on: a snarl drawn short is not to be
        # held open for half a second, least of all by the strum that
        # started it.)
        hold = int(wait * min(1.0, self._snarl_stretch))
        if (0 < shared <= fade and shared >= self._shared_cap and not self._closing
                and self._since_pluck <= hold and hold > 0):
            self._closing = True
            self._wait_left = shared + hold        # the limit is `shared` away
            self._wait_span = hold
        waiting = self._wait_left > 0
        # For the window to show: how deep the snarl is as this block starts
        # (0 = none), and which strings are ringing, one bit each.
        self.snarl_depth = self.flicker * (
            1.0 if self._snarl_held or (waiting and shared > 0)
            else max(min(1.0, shared / fade) if shared > 0 else 0.0, held))
        self.ringing = sum(1 << i for i in idxs)
        if waiting:
            self._wait_left = max(0, self._wait_left - frames)
        else:
            self._shared_left = max(0, shared - frames)
            if self._shared_left == 0:
                self._closing = False
        self._shared_cap = max(0, self._shared_cap - frames)
        self._since_pluck = min(1 << 30, self._since_pluck + frames)
        if not self._snarl_held:
            self._held_depth = max(0.0, held - frames / fade)
        if not outs:
            return mix

        # The snarl: while it lasts the ringing strings take turns on the
        # single pickup wire, a slot of 32 samples each, and the others are
        # dimmed (to nothing at full depth). At its end the dimming eases
        # off over SNARL_FADE seconds, so it opens into the chord instead of
        # jumping back to it. One string alone has no one to share with.
        if (shared > 0 or held > 0.0) and len(outs) > 1 and self.flicker > 0.0:
            for s in range(frames // _SLOT):
                left = shared - s * _SLOT
                depth = min(1.0, left / fade) if left > 0 else 0.0
                if waiting and shared > 0:
                    depth = 1.0                 # holding on: not opening out yet
                if self._snarl_held:
                    depth = 1.0
                else:
                    depth = max(depth, held - s * _SLOT / fade)
                if depth <= 0.0:
                    break                       # it only falls from here on
                dim = np.float32(1.0 - self.flicker * depth)
                owner = idxs[(self._slot0 + s) % len(idxs)]
                a, b = s * _SLOT, (s + 1) * _SLOT
                for i, o in zip(idxs, outs):
                    if i != owner:
                        o[a:b] *= dim
        self._slot0 += frames // _SLOT

        for o in outs:
            mix += o
        mix *= np.float32(0.9 / self.n)

        # Output-side DC block (the pulse's domain DC stays in the string).
        self._dc += 0.2 * (float(mix.mean()) - self._dc)
        mix -= np.float32(self._dc)
        np.clip(mix, -1.0, 1.0, out=mix)
        return mix
