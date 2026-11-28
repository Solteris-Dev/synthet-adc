# envelope.py
"""Playhead-driven automation (Ask 2).

`Curve` is a time->value piecewise-linear breakpoint envelope (values in 0..1),
directly descended from the reference project's `gestures.Curve` but hardened.
`Automation` bundles several named lanes that a looping playhead samples to drive
engine parameters (master gain, brightness, reverb, ...).
"""
import bisect
import math


def _plain_number(value):
    """`value` as a float if it is a plain finite number (not true/false,
    not text, not NaN or infinity), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:                # an integer too large for a float
        return None
    return value if math.isfinite(value) else None


def saved_lane(lane):
    """A lane as a session file holds it -> (breakpoints, resting value).

    The resting value is None when the file gives none. The result is None
    when the lane cannot be used at all: the breakpoints must be a list of
    [time, value] pairs of plain finite numbers, and the resting value, if
    there is one, a plain finite number. Reading them any more loosely has
    let odd things through (the two characters of an object's key were once
    taken for a time and a value)."""
    if not isinstance(lane, dict):
        return None
    raw = lane.get("points", [])
    if not isinstance(raw, (list, tuple)):
        return None
    points = []
    for point in raw:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            return None
        t, v = _plain_number(point[0]), _plain_number(point[1])
        if t is None or v is None:
            return None
        points.append((t, v))
    rest = None
    if "default" in lane:
        rest = _plain_number(lane["default"])
        if rest is None:
            return None
    return points, rest


class Curve:
    """A time -> value curve with linear segments. Times in seconds, values 0..1."""

    def __init__(self, default=0.5):
        # (times, values) as one pair of tuples. Every edit builds a new pair
        # and swaps it in whole: the audio thread samples the curve while the
        # GUI edits it, and must never see times and values of different
        # lengths (an edit in place could show it exactly that).
        self._pts = ((), ())
        self.default = float(default)

    @property
    def t(self):
        return self._pts[0]

    @property
    def v(self):
        return self._pts[1]

    def points(self):
        """The breakpoints as a list of (time, value)."""
        t, v = self._pts
        return list(zip(t, v))

    def set_points(self, points):
        """Replace every breakpoint at once (undo, moving the whole curve)."""
        pts = sorted((max(0.0, float(t)), max(0.0, min(1.0, float(v))))
                     for t, v in points)
        self._pts = (tuple(p[0] for p in pts), tuple(p[1] for p in pts))

    def clear(self):
        self._pts = ((), ())

    def add_point(self, t, v):
        t = max(0.0, float(t))
        v = max(0.0, min(1.0, float(v)))
        ts, vs = self._pts
        i = bisect.bisect_left(ts, t)
        # Replace a point at (nearly) the same time instead of stacking them.
        if i < len(ts) and abs(ts[i] - t) < 1e-4:
            self._pts = (ts, vs[:i] + (v,) + vs[i + 1:])
        else:
            self._pts = (ts[:i] + (t,) + ts[i:], vs[:i] + (v,) + vs[i:])

    def remove_range(self, t0, t1):
        """Delete breakpoints strictly inside (t0, t1). Used by the editor to
        'paint' a stroke: the swept span is cleared before the new endpoint is
        added, so dragging follows the cursor instead of tangling old points."""
        if t1 < t0:
            t0, t1 = t1, t0
        ts, vs = self._pts
        kept = [(t, v) for t, v in zip(ts, vs) if not (t0 < t < t1)]
        self._pts = (tuple(t for t, _ in kept), tuple(v for _, v in kept))

    def sample(self, t):
        ts, vs = self._pts              # one read: a consistent pair
        if not ts:
            return self.default
        if t <= ts[0]:
            return vs[0]
        if t >= ts[-1]:
            return vs[-1]
        i = bisect.bisect_right(ts, t) - 1
        t0, v0 = ts[i], vs[i]
        t1, v1 = ts[i + 1], vs[i + 1]
        k = (t - t0) / max(1e-6, (t1 - t0))
        return v0 + k * (v1 - v0)

    def to_dict(self):
        return {"points": self.points(), "default": self.default}

    def load_dict(self, d):
        self.clear()
        self.default = float(d.get("default", 0.5))
        for t, v in d.get("points", []):
            self.add_point(t, v)


class Automation:
    """Named automation lanes sharing one looping playhead.

    The engine advances `playhead` in its audio callback and reads each lane
    with `sample()`; the GUI edits the same `Curve` objects. That is safe
    because a `Curve` swaps its points in whole on every edit (see `Curve`).
    """

    def __init__(self, seconds=8.0, lanes=("gain", "brightness", "reverb")):
        self.seconds = float(seconds)
        self.lanes = {name: Curve(default=0.5) for name in lanes}
        self.playhead = 0.0
        self.playing = False

    def lane(self, name) -> Curve:
        return self.lanes.setdefault(name, Curve())

    MIN_SECONDS, MAX_SECONDS = 0.5, 60.0

    def set_seconds(self, seconds):
        """Change the loop's length. Nothing is stretched or deleted: points
        beyond a shorter loop's end stay where they are, out of reach, and
        come back when the loop is lengthened again."""
        self.seconds = float(min(self.MAX_SECONDS, max(self.MIN_SECONDS, seconds)))
        return self.seconds

    def advance(self, dt):
        if not self.playing:
            return
        self.playhead += dt
        if self.playhead >= self.seconds:
            # modulo, not one subtraction: the loop may just have been shortened
            self.playhead %= self.seconds

    def sample_all(self):
        return {name: c.sample(self.playhead) for name, c in self.lanes.items()}

    def to_dict(self):
        return {
            "seconds": self.seconds,
            "lanes": {k: c.to_dict() for k, c in self.lanes.items()},
        }

    def load_dict(self, d):
        self.seconds = float(d.get("seconds", self.seconds))
        for name, cd in d.get("lanes", {}).items():
            self.lane(name).load_dict(cd)
