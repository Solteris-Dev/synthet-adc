# ring.py
"""The ring of fifths: the strings laid out as twelve small panels round a
circle, one per key, in the order of the circle of fifths (C at the top, G,
D, A ... going clockwise).

Each panel holds all the strings, running along its side. Reaching across a
panel, outwards or inwards, strums it, and the strings are first fretted to
that panel's chord. The middle of the ring has no strings: moving round
through it gets from one chord to another without a sound. Next to each
other on the ring are the chords that go together (in C: F and G, or with
Shift Dm and Em).

There is only one set of strings. A panel is a place to strum them from,
not a set of its own: strumming a panel frets the strings to its chord, the
way a chord key does.

With Shift held each panel plays its relative minor (C's is Am), the inner
ring of the usual circle-of-fifths diagram.

Pure geometry and music; no Qt. The surface turns pixels into calls here.
"""
import math

SIDES = 12
# Pitch classes round the ring, clockwise from the top.
FIFTHS = (0, 7, 2, 9, 4, 11, 6, 1, 8, 3, 10, 5)
# Spelt with # and b, as the app's note names are (the ♭ glyph comes out
# with a gap after the letter in the app's font).
MAJOR_NAMES = ("C", "G", "D", "A", "E", "B", "F#", "Db", "Ab", "Eb", "Bb", "F")
MINOR_NAMES = ("Am", "Em", "Bm", "F#m", "C#m", "G#m", "Ebm", "Bbm", "Fm", "Cm", "Gm", "Dm")
# What a chord type adds to a major name on the outer ring (see keymap.QUALITIES).
QUALITY_SUFFIX = {"maj": "", "min": "m", "7": "7", "maj7": "maj7", "sus2": "sus2",
                  "sus4": "sus4", "5": "5"}

# Proportions, as fractions of the ring's radius (the middle of the panels).
DEPTH = 0.32            # how far a panel reaches, inside to outside
WIDTH = 0.82            # how much of its side a panel fills (gaps at the corners)
NAME_SIZE = 0.11        # the key names' height
LABEL_ROOM = 0.18       # room outside the panels for the key names
MARGIN = 6              # pixels between the names and the surface's edge
EDGE = 0.12             # of the depth: room between a panel's edge and its first string


def panel_chord(panel, minor=False, quality="maj"):
    """The chord a panel frets: (root pitch class, chord type). With
    `minor` it is the relative minor, three semitones below; otherwise the
    panel's own key with the chord type the keyboard has chosen."""
    pc = FIFTHS[panel % SIDES]
    if minor:
        return (pc + 9) % 12, "min"
    return pc, quality


def panel_name(panel, minor=False, quality="maj"):
    """What the chord a panel frets is called: "C", "Am", "D7"."""
    if minor:
        return MINOR_NAMES[panel % SIDES]
    return MAJOR_NAMES[panel % SIDES] + QUALITY_SUFFIX.get(quality, "")


class Panel:
    """One side of the ring. `nx, ny` point outwards from the middle, `tx,
    ty` along the side, clockwise. `strings` are line segments (x0, y0, x1,
    y1) in pixels, lowest string first."""
    __slots__ = ("index", "angle", "nx", "ny", "tx", "ty", "strings")

    def __init__(self, index, angle, strings):
        self.index, self.angle, self.strings = index, angle, strings
        self.nx, self.ny = math.cos(angle), math.sin(angle)
        self.tx, self.ty = -self.ny, self.nx


class RingLayout:
    """Where the panels and their strings are, for a surface `width` x
    `height` pixels. The ring is as large as fits, centred."""

    def __init__(self, width, height, n_strings=6, low_inside=True):
        self.width, self.height, self.n = float(width), float(height), int(n_strings)
        self.low_inside = bool(low_inside)
        self.cx, self.cy = self.width / 2, self.height / 2
        room = max(10.0, min(self.width, self.height) / 2 - MARGIN)
        self.radius = room / (1 + DEPTH / 2 + LABEL_ROOM)
        self.name_size = self.radius * NAME_SIZE
        self.depth = self.radius * DEPTH
        self.r_in = self.radius - self.depth / 2
        self.r_out = self.radius + self.depth / 2
        self.half = self.radius * math.tan(math.pi / SIDES) * WIDTH
        self.panels = [self._panel(k) for k in range(SIDES)]

    def string_radius(self, string):
        """How far from the middle a string runs."""
        k = string if self.low_inside else self.n - 1 - string
        step = k / (self.n - 1) if self.n > 1 else 0.5
        return self.r_in + self.depth * (EDGE + (1 - 2 * EDGE) * step)

    def _panel(self, k):
        panel = Panel(k, -math.pi / 2 + k * 2 * math.pi / SIDES, [])
        for s in range(self.n):
            r = self.string_radius(s)
            mx, my = self.cx + r * panel.nx, self.cy + r * panel.ny
            panel.strings.append((mx - self.half * panel.tx, my - self.half * panel.ty,
                                  mx + self.half * panel.tx, my + self.half * panel.ty))
        return panel

    def crossed(self, x0, y0, x1, y1):
        """The strings a move from (x0, y0) to (x1, y1) crosses, as (panel,
        string) pairs in the order the move meets them. A move that ends on
        a string's line has crossed it; one that starts on it has not, so
        moving off a line plucks nothing (as with the straight strings)."""
        hits = []
        for panel in self.panels:
            for s, seg in enumerate(panel.strings):
                at = _meets(x0, y0, x1, y1, seg)
                if at is not None:
                    hits.append((at, panel.index, s))
        hits.sort()
        return [(p, s) for _at, p, s in hits]

    def string_at(self, x, y, reach):
        """The string whose line is nearest (x, y), if it is within `reach`
        pixels: (panel, string, px, py), where (px, py) is the nearest point
        on its line. Otherwise None."""
        best, best_d = None, float(reach)
        for panel in self.panels:
            for s, (ax, ay, bx, by) in enumerate(panel.strings):
                length2 = (bx - ax) ** 2 + (by - ay) ** 2
                u = 0.0 if length2 == 0 else \
                    max(0.0, min(1.0, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / length2))
                px, py = ax + u * (bx - ax), ay + u * (by - ay)
                d = math.hypot(x - px, y - py)
                if d <= best_d:
                    best, best_d = (panel.index, s, px, py), d
        return best

    def string_gap(self):
        """Pixels between two neighbouring strings on a panel."""
        return self.depth * (1 - 2 * EDGE) / max(1, self.n - 1)


# A move that starts on a line, as near as arithmetic gets, has not crossed it.
START = 1e-9


def _meets(x0, y0, x1, y1, seg):
    """How far along the move (0..1) it meets the segment, or None. The
    start of the move does not count; its end does."""
    cx, cy, dx, dy = seg
    d = (x1 - x0) * (dy - cy) - (y1 - y0) * (dx - cx)
    if abs(d) < 1e-12:
        return None
    u = ((cx - x0) * (dy - cy) - (cy - y0) * (dx - cx)) / d
    v = ((cx - x0) * (y1 - y0) - (cy - y0) * (x1 - x0)) / d
    if START < u <= 1.0 and 0.0 <= v <= 1.0:
        return u
    return None
