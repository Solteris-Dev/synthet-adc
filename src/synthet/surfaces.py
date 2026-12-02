# surfaces.py
"""Qt widgets. These only capture input and paint — all musical decisions live
in `input_router.InputRouter`, so the surface stays a thin, replaceable skin.

* PerformanceSurface — the play area. Emits normalised pointer (mouse + tablet)
  and keyboard events to the router; draws string lanes, pluck flashes and the
  current pitch readout.
* EnvelopeEditor — draw multi-lane automation; shows the engine's playhead.
* ControlBar — transport, mode switch, envelope-lane picker, save/load.
"""
import math
import sys
import time

from PySide6 import QtCore, QtGui, QtWidgets

from .appearance import AMBER, EDGE, EDITOR, INK, MINT, PANEL, SECONDARY
from .input_router import CLICK_REACH, CLICK_VELOCITY, MODE_LABELS, Mode, Role
from .keymap import UNSHIFTED, typed_key
from .levels import DEFAULT_MASTER_PERCENT, master_db
from .ring import MAJOR_NAMES, MINOR_NAMES, QUALITY_SUFFIX, SIDES, RingLayout
from .synth import note_name

# The ring of fifths (ring.py): the relative minors' colour, beside AMBER for
# the majors, and what the panel says about how to play it.
MINOR_BLUE = "#a8b9ff"
RING_HINT = ("Reach across a side to strum it · move through the middle to change "
             "chord · Shift: the relative minors")

LANE_COLORS = {
    "gain": QtGui.QColor(120, 210, 255),
    "brightness": QtGui.QColor(255, 200, 120),
    "reverb": QtGui.QColor(180, 160, 255),
    "drive": QtGui.QColor(255, 128, 96),
    "bits": QtGui.QColor(140, 255, 170),
    "sustain": QtGui.QColor(255, 140, 190),
    "snarl": QtGui.QColor(235, 80, 105),
}
LANE_NAMES = tuple(LANE_COLORS)
LANE_TIPS = {
    "gain": "Output level of the voice bank.",
    "brightness": "How bright each pluck is.",
    "reverb": "How much reverb is mixed in.",
    "drive": "How hard the overdrive is pushed (strings synth only).",
    "bits": "Bit depth of the bitstring and koto banks.",
    "sustain": "How long notes ring.",
    "snarl": "How long a snarl lasts (Modulo Koto): none at the bottom, up to\n"
             "1.75 s in the middle, twice that at the top. It rests a quarter\n"
             "of the way up.",
}

# Modes that are not ready, and what the Mode list says beside their names.
# DUAL_ANALOG: its pen side was only ever tested with made-up pen events,
# and the first real tablet tried (2026-11-29) did not work with it.
EXPERIMENTAL = {Mode.DUAL_ANALOG: " (experimental)"}

# The synths in the order their buttons are shown: (name the engine and
# sessions use, name on the button, what makes it worth trying). The first is
# the one the app opens on.
SYNTH_BUTTONS = (
    ("modulokoto", "Modulo Koto",
     "A koto strung with two's-complement integers. Notes gate off hard "
     "instead of fading, hard plucks wrap and snarl, and bends move in steps."),
    ("bitstring", "Bitstring",
     "A quantised string: crunchy at low bit depths, with smooth, glassy bends."),
    ("strings", "Strings",
     "Clean plucked strings. The one synth the overdrive runs on."),
)
DEFAULT_SYNTH = SYNTH_BUTTONS[0][0]
SYNTH_COLOR = QtGui.QColor(MINT)

# Rest strips. When the window fills the screen the cursor cannot leave the
# play surface sideways, so there is no way to hover from one string to a
# distant one without strumming those in between. A strip at each side is
# then kept free of strings: moving through it plucks nothing.
# How many turns a second the panel shows while the koto snarls (see
# paintEvent). Each ringing string is lit once in as many turns as there are
# strings ringing, so with two it flickers 6 times a second and with six,
# twice. Only the strings flicker, and they are thin lines.
SNARL_TURNS_SHOWN = 12
# The panel behind them pulses too, between two dark reds: the first pair as
# it comes, the second with "Stronger snarl flicker" switched on. It changes
# colour once in SNARL_PULSE_TURNS turns, which is 3 changes a second: one
# and a half flashes a second, where the usual guideline for photosensitive
# viewers (WCAG 2.3.1) allows three. And neither pair is a flash by that
# guideline's own measure at all: it counts a change of a tenth of full
# brightness or more, and these are under a fiftieth; nor is either a
# saturated red. tests/test_gui.py holds both to those limits.
SNARL_PULSE_TURNS = 4
SNARL_REDS = {False: ((44, 14, 24), (52, 17, 28)),
              True: ((44, 14, 24), (84, 24, 40))}

# How long the choke key has to stay down before it mutes as Esc does. Long
# enough that a choke played in time never mutes by accident.
MUTE_HOLD_SECONDS = 0.6

def caps_lock_state():
    """Whether Caps Lock is on, as the system has it: True or False on
    Windows, None where this does not know how to ask."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetKeyState(0x14) & 1)    # VK_CAPITAL
    except (AttributeError, OSError):
        return None


REST_FRACTION = 0.08            # of the surface's width, each side
REST_MIN, REST_MAX = 56, 160    # pixels
GUIDE_GAP = 26


class PerformanceSurface(QtWidgets.QWidget):
    # The choke key has been held down for MUTE_HOLD_SECONDS: the app mutes,
    # as it does for Esc. (The choke itself was done when the key went down.)
    muteHeld = QtCore.Signal()
    unmuteAsked = QtCore.Signal()            # the choke key, pressed while muted

    def __init__(self, router, n_strings=6, parent=None):
        super().__init__(parent)
        self.router = router
        self.n = n_strings
        self._mute_hold = QtCore.QTimer(self)
        self._mute_hold.setSingleShot(True)
        self._mute_hold.setInterval(int(MUTE_HOLD_SECONDS * 1000))
        self._mute_hold.timeout.connect(self.muteHeld.emit)
        self._snarl_scan = 0            # the physical key that is snarling, if known
        self._plain_name = {}           # physical key -> its name without Shift
        # Small enough to fit a half- or quarter-screen tile; below its
        # minimum a window's panels are drawn over one another.
        self.setMinimumSize(482, 150)
        self.setMouseTracking(True)
        self.setTabletTracking(True)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)

        self._flash = [0.0] * n_strings          # per-string decaying highlight
        self._hand = 0.0                         # 0..1: how far into the Shift look
        self._snarl = 0.0                        # 0..1: how far into the snarl look
        self._ringing = 0                        # the strings ringing, one bit each
        self._pitch_label = ""
        self._cursor_nx = 0.5                     # last mouse x (for the pitch marker)
        self._last = {"mouse": None, "tablet": None}   # (x, y, t) per device
        # Whether a device's next position on the strings is an arrival from
        # somewhere else: it was last seen in a rest strip, or (the pen, which
        # has no enter event of its own) it has not been seen yet, or was the
        # last thing moving when the pointer left the surface. A string it
        # arrives on is plucked. A position that only restarts a gesture where
        # the pointer already was (after a click, or the pen lifting) is not
        # an arrival, and neither is the other device coming or going.
        self._arriving = {"mouse": False, "tablet": True}
        self._last_device = None                 # which of the two moved last
        # Rest strips: None = only when the window is maximized or full
        # screen; True / False force them on or off.
        self.rest_strips = None
        # What is written on the surface; both can be switched off in Settings.
        self.show_readout = True                 # the mode, and the pitch or chord
        self.show_hints = True                   # the line on how to play
        self.strong_flicker = False              # a wider pulse in a snarl (Settings)
        # Whatever is guiding the player, if anything: the first steps (see
        # firststeps.py), and later a demo. The panel writes its caption
        # where the readout goes, draws its pointer and lights its strings.
        self.guide = None
        self._skip_rect = None                   # where "Skip" is, when it is shown
        self._ring_cache = None                  # the ring's layout, for this size
        self.caps_lock_state = caps_lock_state   # True / False, or None: unknown here

        router.on_strum = self._on_strum
        router.on_pitch = self._on_pitch
        router.on_played = self._on_played

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(16)                     # ~60 fps

    # -- feedback from the router ----------------------------------------
    def _on_strum(self, string, vel):
        if 0 <= string < self.n:
            self._flash[string] = min(1.0, max(self._flash[string], 0.4 + vel))

    def _on_pitch(self, label):
        self._pitch_label = label

    def _on_played(self, kind, string=None):
        if self.guide is not None:
            if string is not None and getattr(self.router.engine, "muted", False):
                return          # a pluck while muted made no sound: not told as one
            self.guide.note(kind, string)

    def _tick(self):
        if self.guide is not None:
            self.guide.tick(time.perf_counter())
        self._sync_caps()
        # With Shift down (only the snarl key snarls) the panel changes
        # colour, eased in and out over a few frames, and a plucked string's
        # glow lingers twice as long.
        by_hand = self.router.snarl_is_by_hand
        self._hand += ((1.0 if by_hand else 0.0) - self._hand) * 0.3
        if abs(self._hand - (1.0 if by_hand else 0.0)) < 0.01:
            self._hand = 1.0 if by_hand else 0.0
        fall = 0.03 if by_hand else 0.06
        self._flash = [max(0.0, f - fall) for f in self._flash]
        # A snarl shows too, whatever started it: the engine says how deep
        # it is and which strings are ringing (see paintEvent).
        engine = self.router.engine
        depth = float(getattr(engine, "snarl_depth", 0.0) or 0.0)
        self._snarl += (depth - self._snarl) * 0.4
        if abs(self._snarl - depth) < 0.01:
            self._snarl = depth
        self._ringing = int(getattr(engine, "ringing", 0) or 0)
        self.update()

    # -- the ring of fifths -----------------------------------------------
    @property
    def ring(self):
        """Whether the strings are laid out as the ring of fifths while the
        mouse strums (ring.py). A setting, remembered with the others."""
        return self.router.ring

    @ring.setter
    def ring(self, on):
        self.router.ring = bool(on)
        self.router.shift(False, self._ring_active())   # Shift means something else now
        self._last = {"mouse": None, "tablet": None}
        self.update()

    def _ring_active(self):
        """Whether the ring is what is drawn and strummed now. While a guide
        (the first steps, a demo) is up the straight strings are shown: the
        guides point at them."""
        guide = self.guide if self.guide is not None and not self.guide.done else None
        return self.router.ring_in_use and guide is None

    def ring_layout(self):
        key = (self.width(), self.height(), self.n)
        if self._ring_cache is None or self._ring_cache[0] != key:
            self._ring_cache = (key, RingLayout(self.width(), self.height(), self.n))
        return self._ring_cache[1]

    def _ring_move(self, device, pos, extra_speed=0.0):
        """A strumming move over the ring: every string its path crosses is
        plucked, in the order met, each fretted to its panel's chord."""
        prev = self._last[device]
        speed = self._speed(device, pos, extra_speed)
        self._arriving[device] = False
        if prev is None:
            return                           # where a stroke starts
        for panel, string in self.ring_layout().crossed(prev[0], prev[1], pos.x(), pos.y()):
            self.router.ring_pluck(panel, string, speed)

    def _ring_click(self, pos):
        """A click on a ring string plucks it, as a click on a straight one
        does. True if it did."""
        layout = self.ring_layout()
        hit = layout.string_at(pos.x(), pos.y(), max(2.0, layout.string_gap() * CLICK_REACH * 2))
        if hit is None:
            return False
        panel, string, px, py = hit
        self.router.ring_pluck(panel, string, CLICK_VELOCITY, burst=False, how="click")
        self._last["mouse"] = (px, py, time.perf_counter())   # a drag on starts on the line
        self._arriving["mouse"] = False
        return True

    # -- rest strips ------------------------------------------------------
    def rest_width(self):
        """Width in pixels of the rest strip at each side; 0 when there is
        none. They only exist for hover strumming with the mouse: with
        click-strum you lift off by letting go of the button instead. (The
        ring has none: its middle is where the hand rests.)"""
        if self._ring_active():
            return 0
        on = self.rest_strips
        if on is None:
            window = self.window()
            on = window.isMaximized() or window.isFullScreen()
        if not on or not self.router.hover_strum \
                or self.router.role_of("mouse") is not Role.STRUM:
            return 0
        return int(min(REST_MAX, max(REST_MIN, self.width() * REST_FRACTION)))

    def _strings_span(self):
        """Left and right edge, in pixels, of the part the strings cross."""
        rest = self.rest_width()
        return rest, self.width() - rest

    # -- pointer handling -------------------------------------------------
    def _speed(self, device, pos, extra_speed=0.0):
        """Pointer speed (0..1) since the last tracked position, which this
        call replaces."""
        w, h = max(1, self.width()), max(1, self.height())
        now = time.perf_counter()
        prev = self._last[device]
        speed = extra_speed
        if prev is not None:
            dx, dy = pos.x() - prev[0], pos.y() - prev[1]
            dt = max(1e-3, now - prev[2])
            diag = (w * w + h * h) ** 0.5
            speed = max(speed, ((dx * dx + dy * dy) ** 0.5 / diag) / dt / 6.0)
        self._last[device] = (pos.x(), pos.y(), now)
        return min(1.0, speed)

    def _string_rows(self):
        """The pixel row each string is drawn on."""
        h = self.height()
        if h >= 150 and round(self.router.string_y(0) * h) < GUIDE_GAP:
            span = h - 2 * GUIDE_GAP
            return [GUIDE_GAP + round(i * span / (self.n - 1)) for i in range(self.n)]
        return [int(round(self.router.string_y(i) * h)) for i in range(self.n)]

    def _router_y(self, y):
        """A height in pixels as the router's 0 (top) to 1 (bottom).

        The row a string is drawn on becomes exactly that string's place for
        the router, so a string plucks when the pointer arrives on the line
        you can see, from above or from below. (A plain y / height would put
        most strings a fraction of a pixel away from their drawn row, and the
        pluck one row late from one side.) Between rows, heights are spread
        evenly."""
        h = max(1, self.height())
        y = min(float(h), max(0.0, float(y)))
        pixels = [0.0] + [float(row) for row in self._string_rows()] + [float(h)]
        places = [0.0] + [self.router.string_y(i) for i in range(self.n)] + [1.0]
        for k in range(1, len(pixels)):
            if y <= pixels[k]:
                span = pixels[k] - pixels[k - 1]
                if y == pixels[k] or span <= 0:
                    return places[k]
                return places[k - 1] + (places[k] - places[k - 1]) * (y - pixels[k - 1]) / span
        return 1.0

    def _send(self, device, x, y, speed):
        self.router.pointer_moved(device, x / max(1, self.width()), self._router_y(y), speed)

    def _emit_pointer(self, device, pos, extra_speed=0.0):
        self._send(device, pos.x(), pos.y(), self._speed(device, pos, extra_speed))

    def _enter(self, device, x, y, speed=0.0):
        """The pointer has come onto the strings at (x, y), in pixels: its
        stroke starts here, and a string it came in on is plucked."""
        self.router.pointer_entered(device, x / max(1, self.width()),
                                    self._router_y(y), speed)

    def _pointer(self, device, pos, extra_speed=0.0, arrived=False):
        """A move of the mouse or the pen. While the rest strips are showing
        they are strips for whichever device is strumming; a device that
        bends the pitch has the whole width. `arrived` says this position is
        the device coming onto the surface from outside."""
        strumming = self.router.role_of(device) is Role.STRUM
        if strumming and self._ring_active():
            self._ring_move(device, pos, extra_speed)
        elif strumming and self.rest_width() > 0:
            self._strum_move(device, pos, extra_speed, arrived)
        elif strumming and (arrived or self._arriving[device]):
            self._arriving[device] = False
            self._enter(device, pos.x(), pos.y(), self._speed(device, pos, extra_speed))
        else:
            self._arriving[device] = False
            self._emit_pointer(device, pos, extra_speed)

    def _mouse_pointer(self, pos):
        self._pointer("mouse", pos)

    def _strum_move(self, device, pos, extra_speed=0.0, arrived=False):
        """A strumming move while the rest strips are showing. Only the part
        of the move that lies over the strings strums: a stroke starts where
        the path comes in over a strip's edge and ends where it goes back out,
        so a quick diagonal entry cannot skip a string or pluck one it only
        passed while still over the strip."""
        lo, hi = self._strings_span()
        prev = self._last[device]
        speed = self._speed(device, pos, extra_speed)   # timing carries on through the strips
        x1, y1 = pos.x(), pos.y()
        x0, y0 = (prev[0], prev[1]) if prev is not None else (x1, y1)
        started_over = prev is not None and lo <= x0 <= hi
        # Coming out of a strip is arriving; so is whatever the caller or an
        # earlier move marked as such. Starting again where the pointer
        # already was (no earlier position: a click, the pen lifting) is not.
        arrived = (arrived or self._arriving[device]
                   or (prev is not None and not started_over))
        # The stretch a..b of this move (as fractions of it) over the strings.
        if x0 == x1:
            a, b = (0.0, 1.0) if lo <= x1 <= hi else (1.0, 0.0)
        else:
            ta, tb = (lo - x0) / (x1 - x0), (hi - x0) / (x1 - x0)
            a, b = max(0.0, min(ta, tb)), min(1.0, max(ta, tb))
        if a > b:                               # in a strip
            self.router.pointer_released(device)
            self._arriving[device] = True       # wherever it goes next, it comes from here
            return
        self._arriving[device] = False
        if not started_over:                    # the stroke starts here
            sx, sy = x0 + (x1 - x0) * a, y0 + (y1 - y0) * a
            if arrived:
                self._enter(device, sx, sy, speed)
            else:
                self.router.pointer_released(device)
                self._send(device, sx, sy, 0.0)
        self._send(device, x0 + (x1 - x0) * b, y0 + (y1 - y0) * b, speed)
        if b < 1.0:                             # went out into a strip
            self.router.pointer_released(device)
            self._arriving[device] = True

    def _click_pluck(self, pos):
        """A click on a string plucks it (while the mouse strums; see
        InputRouter.pointer_pressed). True if it did. The stroke that may
        follow starts from the string's own row, here as in the router, so a
        drag on from the click does not pluck the same string again."""
        if self._ring_active():
            return self.router.role_of("mouse") is Role.STRUM and self._ring_click(pos)
        lo, hi = self._strings_span()
        if not lo <= pos.x() <= hi:
            return False                        # in a rest strip: no strings there
        string = self.router.pointer_pressed("mouse", self._router_y(pos.y()))
        if string is None:
            return False
        self._last["mouse"] = (pos.x(), float(self._string_rows()[string]),
                               time.perf_counter())
        self._arriving["mouse"] = False
        return True

    def mouseMoveEvent(self, ev):
        self._last_device = "mouse"
        self._shift(ev)                 # Shift may have gone down elsewhere
        self._cursor_nx = ev.position().x() / max(1, self.width())
        # Strumming can respond to a bare hover (running the cursor across the
        # strings plucks them) — toggleable in Settings. When hover-strum is
        # off, strumming needs a held button (click-drag). Pitch always wants a
        # deliberate drag, so it only ever fires while the button is held.
        strumming = self.router.role_of("mouse") is Role.STRUM
        hover_ok = strumming and self.router.hover_strum
        if hover_ok or (ev.buttons() & QtCore.Qt.LeftButton):
            self._mouse_pointer(ev.position())

    def enterEvent(self, ev):
        # Fresh gesture on (re-)entry: clear the velocity tracker AND the strum
        # baseline, so re-entering at the far end can't sweep every string in
        # one phantom stroke. A deliberate fast sweep from within still fires.
        self._last["mouse"] = None
        self.router.pointer_released("mouse")
        # A hover strum starts where the cursor came in, so a sweep from
        # outside the surface plucks the first string it meets too, and one
        # that comes in exactly on a string plucks that string.
        if self.router.role_of("mouse") is Role.STRUM and self.router.hover_strum \
                and hasattr(ev, "position"):
            self._pointer("mouse", ev.position(), arrived=True)

    def leaveEvent(self, ev):
        # The pen has no enter event of its own, so its going is what is
        # noted: if it was the pen that took the pointer off the surface,
        # wherever it is seen next it has come from outside.
        if self._last_device == "tablet":
            self._arriving["tablet"] = True
        super().leaveEvent(ev)

    _offer_rect = None          # where the guide's second button is, when it has one

    def _offer_pressed(self, pos):
        """Whether a press at `pos` is on the guide's second button (the
        first steps' way into the demo). As for Skip, it plucks nothing."""
        return (self.guide is not None and self._offer_rect is not None
                and callable(getattr(self.guide, "accept", None))
                and self._offer_rect.contains(pos.toPoint()))

    def _skip_pressed(self, pos):
        """Whether a press at `pos` is on the guide's button ("Skip" for
        the first steps, "Stop" for a demo). It is then the guide's, and
        plucks nothing. Everywhere else the panel plays as ever while a
        guide is up: the first steps are done with the player's own hands,
        and a demo can be played along with."""
        return (self.guide is not None and self._skip_rect is not None
                and self._skip_rect.contains(pos.toPoint()))

    def mousePressEvent(self, ev):
        self.setFocus()
        if self._offer_pressed(ev.position()):
            self._offer_rect = None
            self.guide.accept()
            return
        if self._skip_pressed(ev.position()):
            self.guide.skip()
            return
        self._shift(ev)
        self._cursor_nx = ev.position().x() / max(1, self.width())
        if ev.button() == QtCore.Qt.LeftButton:
            self._last["mouse"] = None
            if not self._click_pluck(ev.position()):
                self._mouse_pointer(ev.position())
        elif ev.button() == QtCore.Qt.RightButton:
            if self.router.role_of("mouse") is Role.PITCH:
                self.router.reset_pitch()    # right-click zeroes the bend
            else:
                # While the mouse strums, the right button plucks a string
                # as the left one does (until it is given something of its
                # own to do). It starts no stroke: only the left button drags.
                self._click_pluck(ev.position())

    def mouseReleaseEvent(self, ev):
        self.router.pointer_released("mouse")
        self._last["mouse"] = None

    def tabletEvent(self, ev):
        # A pen/Wacom is a *second* analog device — this is what enables the
        # DUAL_ANALOG mode (tablet=pitch while the mouse strums).
        self._last_device = "tablet"
        pos = ev.position()
        pressure = float(ev.pressure())
        if ev.type() == QtCore.QEvent.TabletRelease:
            self.router.pointer_released("tablet")
            self._last["tablet"] = None
        else:
            self._pointer("tablet", pos, extra_speed=pressure)
        ev.accept()

    # -- keyboard handling ------------------------------------------------
    def _shift(self, ev):
        """Note from any event whether Shift and Alt are down. While Shift
        is, only the snarl key snarls, or in the ring the panels play their
        relative minors (see InputRouter.shift); while Alt is, a chord
        change bends the ringing strings into the new chord instead of
        leaving them to ring out."""
        self.router.shift(bool(ev.modifiers() & QtCore.Qt.ShiftModifier), self._ring_active())
        self.router.bend_into = bool(ev.modifiers() & QtCore.Qt.AltModifier)

    def _sync_caps(self, pressed=False):
        """Make the snarl by hand follow Caps Lock (InputRouter.caps_lock).
        Where the system says whether it is on, that is what counts, so the
        keyboard's light and the instrument always agree, even when it was
        switched in another window. Elsewhere a press of the key toggles."""
        on = self.caps_lock_state()
        if on is None:
            if not pressed:
                return
            on = not self.router._caps
        self.router.caps_lock(on)

    def _played_key(self, ev):
        """The key in a key event as the instrument plays it. Shift is a
        control here, not a way to type, so a key means the same with Shift
        down as without: the snarl key is still the snarl key though it then
        types ~, and 1 still plucks though it types !. (Unless what it types
        with Shift has been given a job of its own.)"""
        name, scan = key_name(ev), ev.nativeScanCode()
        if not ev.modifiers() & QtCore.Qt.ShiftModifier:
            if scan and name:
                self._plain_name[scan] = name   # which key this is, for later
            return name
        if self.router.knows(name):
            return name
        return self._plain_name.get(scan) or UNSHIFTED.get(name, name)

    def keyPressEvent(self, ev):
        if ev.isAutoRepeat():
            return
        if ev.key() == QtCore.Qt.Key_Shift:
            return self.router.shift(True, self._ring_active())
        if ev.key() == QtCore.Qt.Key_CapsLock:
            return self._sync_caps(pressed=True)
        if ev.key() == QtCore.Qt.Key_Alt:
            self.router.bend_into = True
            return
        self._shift(ev)
        action = self.router.key_pressed(self._played_key(ev))
        if action == "choke":
            if getattr(self.router.engine, "muted", False):
                # Muted: the key that mutes when held unmutes when pressed.
                # No hold is started, or keeping it down would mute again.
                self.unmuteAsked.emit()
            else:
                self._mute_hold.start()     # still down when it runs out: mute
        elif action == "snarl":
            self._snarl_scan = ev.nativeScanCode()

    def keyReleaseEvent(self, ev):
        if ev.isAutoRepeat():
            return
        if ev.key() == QtCore.Qt.Key_Shift:
            return self.router.shift(False, self._ring_active())
        if ev.key() == QtCore.Qt.Key_Alt:
            self.router.bend_into = False
            return
        action = self.router.key_released(self._played_key(ev))
        if action == "choke":
            self._mute_hold.stop()
        elif action == "snarl":
            self._snarl_scan = 0
        elif self._snarl_scan and ev.nativeScanCode() == self._snarl_scan:
            # The same key, though it no longer types the same character
            # (Shift went down meanwhile, and ` became ~): it has come up.
            self.router.release_held()
            self._snarl_scan = 0

    def focusOutEvent(self, ev):
        # A key that is down when the keyboard goes elsewhere is never seen
        # coming up: let go of it here.
        self._mute_hold.stop()
        self.router.release_held()
        self.router.shift(False, self._ring_active())
        self.router.bend_into = False
        self._snarl_scan = 0
        super().focusOutEvent(ev)

    # -- painting ---------------------------------------------------------
    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        r = self.rect()
        hand = self._hand                # 0 = as usual, 1 = Shift is down
        snarl = self._snarl              # 0 = no snarl, 1 = a snarl at full depth

        def blend(usual, with_shift, in_a_snarl=None):
            """A colour as it is now: as usual, eased towards its Shift
            colour, and then towards its snarl colour if it has one."""
            now = [a + (b - a) * hand for a, b in zip(usual, with_shift)]
            if in_a_snarl is not None:
                now = [a + (b - a) * snarl for a, b in zip(now, in_a_snarl)]
            return QtGui.QColor(*(int(round(c)) for c in now))

        # In a snarl the panel warms to a dark red, and pulses with the
        # turns: every SNARL_PULSE_TURNS turns it goes to a second red and
        # back. The two reds are close and dark and the pulse is slow (see
        # SNARL_REDS), so that it is safe to look at; "Stronger snarl
        # flicker" in Settings widens the gap, within the same limits.
        reds = SNARL_REDS[bool(self.strong_flicker)]
        beat = int(time.perf_counter() * SNARL_TURNS_SHOWN) // SNARL_PULSE_TURNS % 2
        background = blend((17, 29, 34), (33, 27, 38), reds[beat])
        p.fillRect(r, background)
        # The strings take turns on the wire 1500 times a second, far too
        # fast to see or to draw. The panel shows the same thing slowed down
        # to SNARL_TURNS_SHOWN turns a second: the string whose turn it is
        # is lit, the others dim. So two ringing strings flicker faster each
        # than six do, as they do on the wire.
        ringing = [i for i in range(self.n) if self._ringing >> i & 1]
        turn = None
        if snarl > 0.0 and len(ringing) > 1:
            turn = ringing[int(time.perf_counter() * SNARL_TURNS_SHOWN) % len(ringing)]
        f = p.font(); f.setPointSize(10); p.setFont(f)
        if self._ring_active():
            self._paint_ring(p, r, turn, snarl)
            return
        small = QtGui.QFont(f); small.setPointSize(10)
        readout_y, hint_y = self._text_lines(p.fontMetrics(), QtGui.QFontMetrics(small))

        guide = self.guide if self.guide is not None and not self.guide.done else None
        if self.router.role_of("mouse") is Role.PITCH:
            p.save()
            if guide is not None:
                below_guide = r.adjusted(0, self._string_rows()[0], 0, 0)
                p.setClipRect(below_guide)
            self._paint_pitch_guides(p, r, readout_y if guide is None else None)
            p.restore()

        # What is drawn is exactly what plucks: the strings run from edge to
        # edge, or with rest strips from one strip's edge to the other's, and
        # each sits on the row where the pointer plucks it (see _router_y).
        rest = self.rest_width()
        left, right = self._strings_span()
        if rest:
            shade = blend((24, 39, 45), (40, 30, 48), (54, 20, 32))
            p.fillRect(QtCore.QRect(0, 0, rest, r.height()), shade)
            p.fillRect(QtCore.QRect(right, 0, r.width() - right, r.height()), shade)

        lit = guide.lit() if guide is not None else {}
        notes = self._string_notes(guide) if self.show_readout else ()
        rows = self._string_rows()
        for i, row in enumerate(rows):
            y = r.top() + row
            glow = max(self._flash[i], lit.get(i, 0.0))
            dimmed = 1.0
            if turn is not None and self._ringing >> i & 1:
                # In a snarl: lit on its turn, darker than a string at rest
                # while it waits for it.
                if i == turn:
                    glow = max(glow, 0.85 * snarl)
                else:
                    glow *= 1.0 - 0.7 * snarl
                    dimmed = 1.0 - 0.45 * snarl
            base = int((69 + 120 * glow) * dimmed)
            # The highlight follows the same color as the output meter.
            pen = QtGui.QPen(blend((base, min(255, base + 23), min(255, base + 29)),
                                   (min(255, base + 65), base + 5, max(0, base - 35))),
                             1 + 2 * glow)
            p.setPen(pen)
            p.drawLine(left, y, right, y)
            if rest:                    # a mark to aim at from inside the strip
                p.setPen(QtGui.QColor(EDGE))
                p.drawLine(left - 12, y, left - 3, y)
                p.drawLine(right + 3, y, right + 12, y)
            if i < len(notes) and notes[i] is not None:
                p.save()
                if guide is not None:
                    note_font = QtGui.QFont(f)
                    note_font.setPointSize(8)
                    p.setFont(note_font)
                self._paint_string_note(p, right, y, notes[i], background, glow,
                                        minimum_top=rows[0] if guide is not None else 0)
                p.restore()

        # Playing instruction and pitch readout, above the first string.
        text_x = left + 4 if rest else r.left() + 12
        if guide is not None:
            self._paint_guide(p, r, guide, left, right)      # in the readout's place
            p.setFont(f)
        else:
            self._skip_rect = None
        top_y = readout_y
        if top_y is None and self.show_hints:
            top_y = min(20, self._string_rows()[0] - p.fontMetrics().descent() - 1)
        if top_y is not None and guide is None:
            fm = p.fontMetrics()
            pitch_x = right - 12
            if readout_y is not None:
                mouse_bends = self.router.role_of("mouse") is Role.PITCH
                if mouse_bends:
                    pitch_x -= fm.horizontalAdvance(self.pitch_readout())
                else:
                    pitch = self._pitch_label
                    if not pitch or pitch == "open strings":
                        pitch = "Open strings"
                    pitch_x -= fm.horizontalAdvance(pitch)
                    p.setPen(QtGui.QColor(AMBER))
                    p.drawText(pitch_x, top_y, pitch)
            if self.show_hints:
                muted = getattr(self.router.engine, "muted", False)
                hint = _mode_hint(self.router.mode, self.router.keymap, self.router.hover_strum,
                                  muted=muted)
                p.setPen(QtGui.QColor(AMBER if muted else INK))
            else:
                hint = MODE_LABELS[self.router.mode] + EXPERIMENTAL.get(self.router.mode, "")
                p.setPen(QtGui.QColor(SECONDARY))
            if top_y >= fm.ascent():
                shown = fm.elidedText(hint, QtCore.Qt.ElideRight, max(0, pitch_x - text_x - 12))
                p.drawText(text_x, top_y, shown)

        # The keys that make it an instrument stay in sight, as many as
        # there is room for; the full list is one key away.
        if hint_y is not None:
            p.setFont(small)
            fm = p.fontMetrics()
            strips = "Use the side strips to move without strumming"
            room = right - 12 - text_x
            if rest:
                room -= fm.horizontalAdvance(strips) + 24
            reference = self._keys_line(fm, room)
            reference_x = right - 12 - fm.horizontalAdvance(reference)
            p.setPen(QtGui.QColor(SECONDARY))
            p.drawText(reference_x, hint_y, reference)
            if rest:
                p.drawText(text_x, hint_y, strips)
            p.setFont(f)

    def _paint_ring(self, p, r, turn, snarl):
        """The ring of fifths (ring.py): twelve panels of strings round an
        empty middle, the majors' names outside and the relative minors'
        inside, whichever Shift is playing lit. The panel last strummed is
        outlined, its strings light as they are plucked (and take turns in a
        snarl, as the straight ones do), and its neighbours, the chords
        that go with it, are a shade lighter."""
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        layout = self.ring_layout()
        minor = self.router.relative_minor
        current = self.router.ring_panel
        near = set() if current is None else {(current + 1) % SIDES, (current - 1) % SIDES}
        quality = QUALITY_SUFFIX.get(self.router.quality, "")
        name_px = max(9, int(layout.name_size))
        names = QtGui.QFont(p.font()); names.setPixelSize(name_px)
        for panel in layout.panels:
            k = panel.index

            def at(radius, along):
                return QtCore.QPointF(layout.cx + radius * panel.nx + along * panel.tx,
                                      layout.cy + radius * panel.ny + along * panel.ty)

            body = QtGui.QPolygonF([at(layout.r_in, -layout.half), at(layout.r_in, layout.half),
                                    at(layout.r_out, layout.half), at(layout.r_out, -layout.half)])
            if k == current:
                p.setBrush(QtGui.QColor(31, 46, 54)); p.setPen(QtGui.QPen(QtGui.QColor(MINT), 1.5))
            elif k in near:
                p.setBrush(QtGui.QColor(25, 38, 45)); p.setPen(QtGui.QColor(EDGE))
            else:
                p.setBrush(QtGui.QColor(20, 31, 37)); p.setPen(QtGui.QColor(30, 46, 54))
            p.drawPolygon(body)
            for s, (x0, y0, x1, y1) in enumerate(panel.strings):
                glow = self._flash[s] if k == current else 0.0
                dimmed = 1.0
                if k == current and turn is not None and self._ringing >> s & 1:
                    if s == turn:
                        glow = max(glow, 0.85 * snarl)
                    else:
                        glow *= 1.0 - 0.7 * snarl
                        dimmed = 1.0 - 0.45 * snarl
                base = int((69 + 120 * glow) * dimmed)
                if k in near or k == current:
                    base = int(base * 1.15)
                colour = QtGui.QColor(min(255, base), min(255, base + 23), min(255, base + 29))
                # The low strings a little thicker, as on the instrument.
                p.setPen(QtGui.QPen(colour, 1 + 2 * glow + 0.6 * (self.n - 1 - s) / max(1, self.n - 1)))
                p.drawLine(QtCore.QPointF(x0, y0), QtCore.QPointF(x1, y1))
            # The names: the one Shift is playing bright, the other faint.
            p.setFont(names)
            for text, radius, colour, on in (
                    (MAJOR_NAMES[k] + quality, layout.r_out + name_px * 0.9, AMBER, not minor),
                    (MINOR_NAMES[k], layout.r_in - name_px * 0.9, MINOR_BLUE, minor)):
                c = QtGui.QColor(colour)
                c.setAlphaF(1.0 if on else 0.35)
                p.setPen(c)
                spot = at(radius, 0)
                box = QtCore.QRectF(spot.x() - 40, spot.y() - name_px, 80, 2 * name_px)
                p.drawText(box, QtCore.Qt.AlignCenter, text)
        # The middle: what the strings hold.
        middle = QtGui.QFont(p.font()); middle.setPixelSize(max(12, int(layout.radius * 0.2)))
        middle.setBold(True)
        p.setFont(middle)
        held = self._pitch_label if current is not None else ""
        p.setPen(QtGui.QColor(INK if held else SECONDARY))
        box = QtCore.QRectF(layout.cx - layout.r_in, layout.cy - layout.r_in,
                            2 * layout.r_in, 2 * layout.r_in)
        if held:
            p.drawText(box, QtCore.Qt.AlignCenter, held)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        # How to play it, top left, as the straight strings have theirs.
        if self.show_hints or getattr(self.router.engine, "muted", False):
            small = QtGui.QFont(p.font()); small.setPointSize(10); small.setBold(False)
            p.setFont(small)
            fm = p.fontMetrics()
            muted = getattr(self.router.engine, "muted", False)
            hint = (_mode_hint(self.router.mode, self.router.keymap, self.router.hover_strum,
                               muted=True) if muted else RING_HINT)
            p.setPen(QtGui.QColor(AMBER if muted else INK))
            left_room = int(layout.cx - layout.r_out - 24)
            if left_room > 160:                 # beside the ring, wrapped
                p.drawText(QtCore.QRect(12, 12, left_room, r.height() - 24),
                           QtCore.Qt.TextWordWrap, hint.replace(" · ", "\n"))
            else:
                p.drawText(12, 8 + fm.ascent(),
                           fm.elidedText(hint, QtCore.Qt.ElideRight, r.width() - 24))

    def _keys_line(self, metrics, room):
        """The line under the strings: the fullest of _keys_hint's lines
        that is no wider than `room` pixels in `metrics`."""
        lines = _keys_hint(self.router.mode, self.router.keymap)
        return next((line for line in lines if metrics.horizontalAdvance(line) <= room),
                    lines[-1])

    def _string_notes(self, guide):
        """Show assigned pitches, or the ringing pitches during playback."""
        engine = self.router.engine
        bank = getattr(engine, "synth", None)
        if not callable(getattr(guide, "progress", None)):
            return getattr(bank, "base", ())
        if getattr(engine, "muted", False):
            return ()
        return tuple(note if voice.active else None
                     for note, voice in zip(getattr(bank, "_held", ()), getattr(bank, "voices", ())))

    def _paint_string_note(self, p, right, row, note, background, glow, minimum_top):
        label = note_name(note)
        metrics = p.fontMetrics()
        width = metrics.horizontalAdvance(label)
        height = metrics.height()
        x = right - width - 14
        box = QtCore.QRect(x - 4, max(minimum_top, row - height // 2), width + 8, height)
        p.fillRect(box, background)
        p.setPen(QtGui.QColor(MINT if glow > 0.3 else SECONDARY))
        p.drawText(x, box.top() + metrics.ascent(), label)

    def _guide_keys(self, prefix):
        """The keys bound to the controls whose names start with `prefix`."""
        return " ".join(self.router.keymap.keys(prefix)) or "(no key)"

    def _guide_caption(self, guide):
        """What the guide says now, with the keys as they are bound."""
        keys = self._guide_keys
        return guide.caption(keys, hover=self.router.hover_strum,
                             strumming=self.router.role_of("mouse") is Role.STRUM,
                             muted=bool(getattr(self.router.engine, "muted", False)))

    def _paint_guide(self, p, r, guide, left, right):
        """The guide's caption in a band across the top, with how far along
        it is and "Skip" at the right; its pointer, drawn where the hand
        should go; and (in the loop over the strings) the strings it lights.

        The band goes in the gap above the first string where the gap can
        hold it, in the largest type that fits there and across; on a panel
        too short for that it is drawn over the top string, small."""
        caption = self._guide_caption(guide)
        rows = self._string_rows()
        # The guide's button, at the right. A demo's is the only thing that
        # ends it, so it is drawn as a button to be seen; the first steps'
        # "Skip" is quiet.
        loud = bool(getattr(guide, "stop_loud", False))
        skip = f"\u25a0 {guide.stop_word}" if loud else f"{guide.stop_word} \u2715"
        # What goes before the buttons: the guide's title, and for one that
        # runs on a clock (a demo, a file) how far along it is. Where room
        # is short the title goes first and the time stays; the line under
        # the band is there at any width.
        tails = [guide.title(), ""]
        progress = getattr(guide, "progress", None)
        progress = progress() if callable(progress) else None
        if progress is not None and progress[1] > 0:
            gone, in_all = (int(seconds) for seconds in progress)
            clock = f"{gone // 60}:{gone % 60:02d} / {in_all // 60}:{in_all % 60:02d}"
            tails = [f"{guide.title()}  {clock}", clock, ""]
        else:
            progress = None
        small = QtGui.QFont(p.font()); small.setPointSize(9)
        sm = QtGui.QFontMetrics(small)
        button_font = QtGui.QFont(small)
        if loud:
            button_font.setPointSize(10)
            button_font.setBold(True)
        bm = QtGui.QFontMetrics(button_font)
        skip_w = bm.horizontalAdvance(skip) + (30 if loud else 18)
        width = right - left
        # A second button, when the guide offers something (the first steps'
        # way into the demo): to the left of Skip, and drawn to be seen.
        offer = getattr(guide, "offer", None)
        offer = offer() if callable(offer) else None
        offer_font = QtGui.QFont(small); offer_font.setPointSize(10); offer_font.setBold(True)
        offer_text = f"\u25b6 {offer}" if offer else ""
        offer_w = QtGui.QFontMetrics(offer_font).horizontalAdvance(offer_text) + 26 if offer else 0
        self._offer_rect = None
        skip_w += offer_w               # the room both buttons take, at the right
        chosen = None
        for tail in tails:
            tail_w = sm.horizontalAdvance(tail) + 16 if tail else 0
            for size, bold in ((12, True), (11, True), (10, True), (10, False), (9, False)):
                font = QtGui.QFont(p.font()); font.setPointSize(size); font.setBold(bold)
                fm = QtGui.QFontMetrics(font)
                fits_across = fm.horizontalAdvance(caption) <= width - skip_w - tail_w - 20
                fits_above = fm.height() + 4 <= rows[0] - 2
                if fits_across and fits_above:
                    chosen = (font, fm, tail)
                    break
            if chosen:
                break
        over_a_string = chosen is None          # too short or too narrow: small, over the top
        if over_a_string:
            font = QtGui.QFont(small)
            chosen = (font, QtGui.QFontMetrics(font), "")
        font, fm, tail = chosen
        with_tail = bool(tail)
        height = fm.height() + 4
        band = QtCore.QRect(left, r.top(), width, height)
        # Where it lies over the top string, the string shows through it.
        p.fillRect(band, QtGui.QColor(10, 10, 14, 150 if over_a_string else 225))
        baseline = band.top() + 2 + fm.ascent()
        skip_w -= offer_w
        self._skip_rect = QtCore.QRect(band.right() - skip_w + 1, band.top(), skip_w, height)
        if offer:
            self._offer_rect = QtCore.QRect(self._skip_rect.left() - offer_w, band.top(),
                                            offer_w, height)
        skip_w += offer_w
        room = width - skip_w - (sm.horizontalAdvance(tail) + 16 if with_tail else 0) - 20
        p.setFont(font)
        p.setPen(QtGui.QColor(255, 226, 150))
        shown = fm.elidedText(caption, QtCore.Qt.ElideRight, room)
        p.drawText(band.left() + 10, baseline, shown)
        # The keys a demo has down, as key caps after its words.
        cap_x = band.left() + 10 + fm.horizontalAdvance(shown) + 12
        for control in guide.keys_down():
            name = self.router.keymap.key(control) or "?"
            cap_w = max(height - 4, sm.horizontalAdvance(name) + 12)
            if cap_x + cap_w > band.left() + 10 + room:
                break
            cap = QtCore.QRectF(cap_x, band.top() + 2, cap_w, height - 4)
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(255, 226, 150))
            p.drawRoundedRect(cap, 4, 4)
            p.setRenderHint(QtGui.QPainter.Antialiasing, False)
            p.setBrush(QtCore.Qt.NoBrush)
            p.setFont(small)
            p.setPen(QtGui.QColor(20, 20, 26))
            p.drawText(cap, QtCore.Qt.AlignCenter, name)
            cap_x += cap_w + 5
        p.setFont(small)
        if with_tail:
            p.setPen(QtGui.QColor(140, 140, 156))
            p.drawText(self._skip_rect.left() - offer_w - sm.horizontalAdvance(tail) - 8,
                       baseline, tail)
        if self._offer_rect is not None:
            face = QtCore.QRectF(self._offer_rect).adjusted(3, 2, -3, -2)
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(255, 226, 150))
            p.drawRoundedRect(face, 4, 4)
            p.setBrush(QtCore.Qt.NoBrush)
            p.setRenderHint(QtGui.QPainter.Antialiasing, False)
            p.setFont(offer_font)
            p.setPen(QtGui.QColor(20, 20, 26))
            p.drawText(face, QtCore.Qt.AlignCenter, offer_text)
            p.setFont(small)
        face = QtCore.QRectF(self._skip_rect).adjusted(3, 2, -3, -2)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        if loud:
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(176, 48, 64))
            p.drawRoundedRect(face, 4, 4)
            p.setPen(QtGui.QColor(255, 255, 255))
        else:
            p.setPen(QtGui.QPen(QtGui.QColor(90, 90, 104), 1))
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawRoundedRect(face, 4, 4)
            p.setPen(QtGui.QColor(205, 205, 220))
        p.setBrush(QtCore.Qt.NoBrush)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        p.setFont(button_font)
        p.drawText(face, QtCore.Qt.AlignCenter, skip)
        p.setFont(small)
        if progress is not None:
            done = max(0.0, min(1.0, progress[0] / progress[1]))
            line = QtCore.QRect(band.left(), band.bottom() - 1, band.width(), 2)
            p.fillRect(line, QtGui.QColor(70, 70, 84))
            p.fillRect(QtCore.QRect(line.left(), line.top(), int(round(line.width() * done)), 2),
                       QtGui.QColor(255, 226, 150))

        # Words on the strings themselves (the first steps: each string's
        # number key, at its left end).
        labels = getattr(guide, "labels", None)
        labels = labels(self._guide_keys) if callable(labels) else {}
        for string, text in labels.items():
            if 0 <= string < len(rows):
                cap_w = max(20, sm.horizontalAdvance(text) + 12)
                # On its string, but clear of the band above the first one
                # and of the hint line below the last.
                top = max(band.bottom() + 3, min(r.top() + rows[-1] - 10, r.top() + rows[string] - 8))
                cap = QtCore.QRectF(left + 14, top, cap_w, 16)
                p.setRenderHint(QtGui.QPainter.Antialiasing, True)
                p.setPen(QtGui.QPen(QtGui.QColor(255, 226, 150), 1))
                p.setBrush(QtGui.QColor(20, 20, 26))
                p.drawRoundedRect(cap, 4, 4)
                p.setRenderHint(QtGui.QPainter.Antialiasing, False)
                p.setBrush(QtCore.Qt.NoBrush)
                p.setPen(QtGui.QColor(255, 226, 150))
                p.drawText(cap, QtCore.Qt.AlignCenter, text)

        # The pointer: a mark for the hand, not a copy of the real cursor.
        muted = bool(getattr(self.router.engine, "muted", False))
        where = guide.pointer() if self.router.role_of("mouse") is Role.STRUM and not muted else None
        if where is None:
            return
        gap = rows[1] - rows[0] if len(rows) > 1 else 30
        x = left + 0.62 * width
        # Kept whole below the band and clear of the hint line under the
        # last string, however far past the strings the list sends it.
        highest = band.bottom() + 8.0
        last_row = r.top() + rows[-1]
        lowest = max(highest, last_row - 6.0)
        y = r.top() + rows[0] + where[1] * gap
        if where[0] != "press":             # a place to click stays on its string
            y = max(highest, min(lowest, y))
        # Keep the pointer ink between the band and the last string.
        # The ring can meet either edge while its center stays on the target.
        p.save()
        p.setClipRect(QtCore.QRectF(left, band.bottom() + 1.0, width,
                                    last_row - band.bottom()))
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        amber = QtGui.QColor(255, 226, 150)
        if where[0] == "press":                 # a ring closing in on the place to click
            radius = 26.0 - 17.0 * where[2]
            p.setPen(QtGui.QPen(amber, 2))
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawEllipse(QtCore.QPointF(x, y), radius, radius)
        else:                                   # the path the hand goes up and down
            p.setPen(QtGui.QPen(QtGui.QColor(255, 226, 150, 70), 1, QtCore.Qt.DashLine))
            p.drawLine(QtCore.QPointF(x, highest), QtCore.QPointF(x, last_row))
        p.setPen(QtGui.QPen(QtGui.QColor(20, 20, 26), 1))
        p.setBrush(amber)
        p.drawEllipse(QtCore.QPointF(x, y), 6.0, 6.0)
        p.setBrush(QtCore.Qt.NoBrush)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        p.restore()

    def _text_lines(self, readout_metrics, hint_metrics):
        """Baselines (y) for the readout and the hint line. They go in the
        gaps above the first string and below the last, wherever the strings
        are, so text is never written across a string. A line is None when it
        is switched off, or when the surface is so short that its gap cannot
        hold it (F1 still lists every control)."""
        h = self.height()
        rows = self._string_rows()
        first, last = rows[0], rows[-1]
        readout = hint = None
        if self.show_readout:
            readout = min(20, first - readout_metrics.descent() - 1)
            if readout - readout_metrics.ascent() < -2:      # would be cut off at the top
                readout = None
        if self.show_hints:
            hint = max(h - 7, last + hint_metrics.ascent() + 1)
            if hint + hint_metrics.descent() > h + 1:        # cut off at the bottom
                hint = None
        return readout, hint

    def pitch_marks(self):
        """Where the two pitch markers go, in semitones: the bend that is
        sounding, and the bend under the cursor (what pressing there would
        give; on the grid when Snap is on). They differ whenever the cursor
        has moved without a button held, or the bend was put back to zero."""
        under = (self._cursor_nx - 0.5) * float(self.router.pitch_range)
        if self.router.snap:
            under = float(round(under))
        return float(self.router.current_bend), under

    def pitch_readout(self):
        """The bend that is sounding, as the surface writes it."""
        tag = "SNAP" if self.router.snap else "free"
        return f"{self.router.current_bend:+.1f} st · {tag}"

    def _paint_pitch_guides(self, p, r, readout_y=20):
        """Vertical semitone grid and two markers to coordinate bends.

        Centre (x = 0.5) is bend 0; each in-tune semitone gets a tick, brighter
        at the octaves. The solid amber line and the number beside the
        readout are the bend that is sounding. The thin dashed line follows
        the cursor: where the bend would go if you pressed there."""
        rng = float(self.router.pitch_range)
        half = int(rng / 2)
        for s in range(-half, half + 1):
            nx = 0.5 + s / rng
            x = int(r.left() + nx * r.width())
            if s == 0:
                p.setPen(QtGui.QPen(QtGui.QColor(120, 210, 255), 2))
            elif s % 12 == 0:
                p.setPen(QtGui.QPen(QtGui.QColor(95, 150, 190), 1))
            else:
                p.setPen(QtGui.QColor(46, 50, 60))
            p.drawLine(x, r.top() + 26, x, r.bottom() - 26)

        sounding, under = self.pitch_marks()
        if under != sounding:
            x = int(r.left() + (0.5 + under / rng) * r.width())
            p.setPen(QtGui.QPen(QtGui.QColor(170, 140, 90), 1, QtCore.Qt.DashLine))
            p.drawLine(x, r.top(), x, r.bottom())
        x = int(r.left() + (0.5 + sounding / rng) * r.width())
        p.setPen(QtGui.QPen(QtGui.QColor(255, 210, 130), 2))
        p.drawLine(x, r.top(), x, r.bottom())
        if readout_y is not None:
            p.setPen(QtGui.QColor(AMBER))
            label = self.pitch_readout()
            p.drawText(r.right() - 12 - p.fontMetrics().horizontalAdvance(label),
                       readout_y, label)


class EnvelopeEditor(QtWidgets.QWidget):
    """Draw automation lanes; the engine's playhead sweeps them (Ask 2).

    On the selected lane:
      left-drag           draw
      right-click         reset the lane to its default
      right-drag          move the whole lane up or down, keeping its shape
      undo() / redo()     step back and forward through those edits
    The mouse wheel makes the loop longer or shorter (all lanes share it).
    """
    MOVE_THRESHOLD = 4               # pixels a right-press must travel to be a drag
    HISTORY = 200                    # edits kept for undo

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.automation = engine.automation
        self.active_lane = "gain"
        self._stroke_t = None            # last painted time within the drag
        self._grab = None                # a right-press in progress, see mousePressEvent
        self.hidden_lanes = set()        # lanes the current synth does not use
        self.show_help = True            # the line of help; off in Settings
        self._undo, self._redo = [], []  # lane states: (name, points, default)
        self.setMinimumHeight(80)
        self.setMouseTracking(True)
        self.setToolTip("Drag to draw the envelope. Right-drag moves the whole curve.\n"
                        "Right-click resets it. Ctrl+Z undoes an edit.\n"
                        "Use the wheel to change the loop length.")
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(16)

    def set_active_lane(self, name):
        self.active_lane = name

    def set_hidden_lanes(self, names):
        """Lanes the current synth does not use: their curves are not drawn."""
        self.hidden_lanes = set(names)

    def _edit(self, pos):
        w, h = max(1, self.width()), max(1, self.height())
        t = min(self.automation.seconds, max(0.0, pos.x() / w * self.automation.seconds))
        v = 1.0 - pos.y() / h
        lane = self.automation.lane(self.active_lane)
        # Paint semantics: clear whatever the drag swept over since the last
        # point, then set the new endpoint. The curve then follows the cursor
        # exactly instead of tangling with points from earlier passes.
        if self._stroke_t is not None:
            lane.remove_range(self._stroke_t, t)
        lane.add_point(t, v)
        self._stroke_t = t

    # -- undo / redo ------------------------------------------------------
    def _state(self, name):
        lane = self.automation.lane(name)
        return (name, lane.points(), lane.default)

    def _apply(self, state):
        name, points, default = state
        self.automation.lane(name).set_points(points)
        self.engine.set_lane_rest(name, default)

    def _remember(self, name):
        """Call once at the start of an edit, before anything changes."""
        self._undo.append(self._state(name))
        del self._undo[:-self.HISTORY]
        self._redo.clear()

    def undo(self):
        """Take back the last edit. Returns the lane's name, or None when
        there is nothing to undo."""
        if not self._undo:
            return None
        state = self._undo.pop()
        self._redo.append(self._state(state[0]))
        self._apply(state)
        return state[0]

    def redo(self):
        if not self._redo:
            return None
        state = self._redo.pop()
        self._undo.append(self._state(state[0]))
        self._apply(state)
        return state[0]

    def clear_history(self):
        """Forget the edits (a session was loaded: they no longer apply)."""
        self._undo.clear()
        self._redo.clear()

    def take_history(self):
        """The edits that can be undone and redone, handed over and
        forgotten here: for give_history, when the synth they belong to is
        back (a demo borrowed another one for a while)."""
        history = (list(self._undo), list(self._redo))
        self.clear_history()
        return history

    def give_history(self, history):
        """Put back what take_history handed over."""
        self._undo[:], self._redo[:] = list(history[0]), list(history[1])

    # -- whole-lane edits -------------------------------------------------
    def reset_lane(self, name=None):
        """Back to the current synth's default for this lane: its built-in
        curve (usually none) and its built-in resting value."""
        name = name or self.active_lane
        self._remember(name)
        self.automation.lane(name).set_points(self.engine.lane_default_points(name))
        self.engine.set_lane_rest(name, self.engine.lane_default(name))

    def _move_lane(self, grab, dy):
        """Shift the lane by `dy` pixels from where the drag began. The shift
        is worked out from the lane as it was at the press, and stops when
        the curve's top or bottom meets the edge, so the shape is never
        squashed and dragging back gives the same curve again."""
        name, points, default = grab["state"]
        dv = -dy / max(1, self.height())
        if points:
            values = [v for _t, v in points]
            dv = min(1.0 - max(values), max(-min(values), dv))
            self.automation.lane(name).set_points([(t, v + dv) for t, v in points])
        else:                            # nothing drawn: move the resting value
            self.engine.set_lane_rest(name, default + dv)

    # -- mouse ------------------------------------------------------------
    def mousePressEvent(self, ev):
        if ev.button() == QtCore.Qt.LeftButton:
            self._remember(self.active_lane)
            self._stroke_t = None        # begin a fresh stroke
            self._edit(ev.position())
        elif ev.button() == QtCore.Qt.RightButton:
            # Not known yet whether this is a click (reset) or a drag (move):
            # decided by how far it travels before the button comes up. A
            # drag in any direction stops it being a click; only the up-and-
            # down part of it moves the lane.
            self._grab = {"x": ev.position().x(), "y": ev.position().y(),
                          "click": True, "moved": False,
                          "state": self._state(self.active_lane)}

    def mouseMoveEvent(self, ev):
        if ev.buttons() & QtCore.Qt.LeftButton:
            self._edit(ev.position())
        elif (ev.buttons() & QtCore.Qt.RightButton) and self._grab is not None:
            grab = self._grab
            dx = ev.position().x() - grab["x"]
            dy = ev.position().y() - grab["y"]
            if max(abs(dx), abs(dy)) >= self.MOVE_THRESHOLD:
                grab["click"] = False
            if not grab["moved"] and abs(dy) >= self.MOVE_THRESHOLD:
                grab["moved"] = True
                self._remember(grab["state"][0])
            if grab["moved"]:
                self._move_lane(grab, dy)

    def mouseReleaseEvent(self, ev):
        self._stroke_t = None
        if ev.button() == QtCore.Qt.RightButton and self._grab is not None:
            grab, self._grab = self._grab, None
            # Where the button came up counts too: a release far from the
            # press is a drag even if no move was seen in between.
            dx = ev.position().x() - grab["x"]
            dy = ev.position().y() - grab["y"]
            if grab["click"] and max(abs(dx), abs(dy)) < self.MOVE_THRESHOLD:
                self.reset_lane(grab["state"][0])

    def wheelEvent(self, ev):
        """Wheel up makes the loop a second longer, wheel down a second
        shorter; with Ctrl held, a tenth of a second. The curves are not
        stretched: time is added to, or taken from, the end."""
        notches = ev.angleDelta().y() / 120.0
        if notches:
            step = 0.1 if ev.modifiers() & QtCore.Qt.ControlModifier else 1.0
            self.change_length(notches * step)
        ev.accept()

    def change_length(self, seconds):
        """Lengthen (or, negative, shorten) the loop; returns the new length."""
        length = round(self.automation.seconds + seconds, 3)
        return self.automation.set_seconds(length)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r = self.rect()
        p.fillRect(r, QtGui.QColor(EDITOR))

        # Time grid: a line per second (per 5 s on a long loop), so the
        # spacing shows the loop's length as the wheel changes it.
        seconds = self.automation.seconds
        every = 1 if seconds <= 20 else 5
        p.setPen(QtGui.QColor(EDGE))
        tick = every
        while tick < seconds - 1e-9:
            x = r.left() + tick / seconds * r.width()
            p.drawLine(int(x), r.top(), int(x), r.bottom())
            tick += every

        for name, curve in self.automation.lanes.items():
            if name in self.hidden_lanes:
                continue
            color = LANE_COLORS.get(name, QtGui.QColor(200, 200, 200))
            active = name == self.active_lane
            pen = QtGui.QPen(color, 2.5 if active else 1.2)
            if not active:
                color = QtGui.QColor(color); color.setAlpha(110); pen.setColor(color)
            p.setPen(pen)
            path = QtGui.QPainterPath()
            steps = max(2, r.width())
            for sx in range(steps):
                t = (sx / steps) * self.automation.seconds
                val = curve.sample(t)
                x = r.left() + sx
                y = r.bottom() - val * r.height()
                path.moveTo(x, y) if sx == 0 else path.lineTo(x, y)
            p.drawPath(path)

        # Playhead.
        ph = self.automation.playhead / max(1e-6, self.automation.seconds)
        x = r.left() + ph * r.width()
        p.setPen(QtGui.QPen(QtGui.QColor(MINT), 1))
        p.drawLine(int(x), r.top(), int(x), r.bottom())

        f = p.font(); f.setPointSize(9); p.setFont(f)
        label = ""
        if self.show_help:
            label = f"{self.active_lane.capitalize()}  ·  {seconds:g} s loop"
        # Optional per-synth readout of the value under the playhead (e.g. the
        # Bitstring shows the current bit depth on its `bits` lane).
        readout = getattr(self.engine.synth, "lane_readout", None)
        if readout is not None:
            val = self.automation.lane(self.active_lane).sample(self.automation.playhead)
            tag = readout(self.active_lane, val)
            if tag:
                label += f"  ·  {tag}" if label else tag
        if label:
            fm = p.fontMetrics()
            width = max(0, r.width() - 20)
            label = fm.elidedText(label, QtCore.Qt.ElideRight, width)
            hint = "Drag to draw · Right-click resets · Wheel changes loop"
            hint_x = r.right() - fm.horizontalAdvance(hint) - 10
            p.fillRect(r.left(), r.top(), fm.horizontalAdvance(label) + 20,
                       fm.height() + 6, QtGui.QColor(EDITOR))
            p.setPen(LANE_COLORS.get(self.active_lane, QtGui.QColor(INK)))
            p.drawText(r.left() + 10, r.top() + 3 + fm.ascent(), label)
            if self.show_help and hint_x > fm.horizontalAdvance(label) + 28:
                p.fillRect(hint_x - 6, r.top(), r.right() - hint_x + 7,
                           fm.height() + 6, QtGui.QColor(EDITOR))
                p.setPen(QtGui.QColor(SECONDARY))
                p.drawText(hint_x, r.top() + 3 + fm.ascent(), hint)


class InstrumentLayout(QtWidgets.QVBoxLayout):
    """Reserve enough height to lay the bars out at the minimum width."""

    def minimumSize(self):
        size = super().minimumSize()
        margins = self.contentsMargins()
        width = size.width() - margins.left() - margins.right()
        height = size.height()
        for index in range(self.count()):
            item = self.itemAt(index)
            if item.hasHeightForWidth():
                height += max(0, item.heightForWidth(width) - item.minimumSize().height())
        return QtCore.QSize(size.width(), height)


class WrapLayout(QtWidgets.QLayout):
    """Lays its items out left to right at their natural size and starts a new
    row when the width runs out, so the bar never forces the window wide. The
    last item is pushed to the right-hand edge of its row."""

    def __init__(self, parent=None, hspacing=14, vspacing=4):
        super().__init__(parent)
        self._items = []
        self._extra_width = {}
        self._hspacing = hspacing
        self._vspacing = vspacing

    def addWidget(self, widget, *, extra_width=0):
        super().addWidget(widget)
        if extra_width:
            self._extra_width[self._items[-1]] = extra_width

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self._extra_width.pop(item, None)
            return item
        return None

    def expandingDirections(self):
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QtCore.QRect(0, 0, width, 0), place=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, place=True)

    def sizeHint(self):
        """Everything on one row."""
        m = self.contentsMargins()
        hints = [item.sizeHint() for item in self._items]
        width = sum(h.width() for h in hints) + self._hspacing * max(0, len(hints) - 1)
        height = max((h.height() for h in hints), default=0)
        return QtCore.QSize(width + m.left() + m.right(), height + m.top() + m.bottom())

    def minimumSize(self):
        """Width of the widest group and height of a single row."""
        m = self.contentsMargins()
        hints = [item.sizeHint() for item in self._items]
        return QtCore.QSize(max((h.width() for h in hints), default=0) + m.left() + m.right(),
                            max((h.height() for h in hints), default=0) + m.top() + m.bottom())

    def rows(self, width):
        """How the items split into rows at this width (lists of items)."""
        m = self.contentsMargins()
        room = width - m.left() - m.right()
        rows, row, used = [], [], 0
        for item in self._items:
            w = item.sizeHint().width()
            if row and used + self._hspacing + w > room:
                rows.append(row)
                row, used = [], 0
            used += w if not row else self._hspacing + w
            row.append(item)
        if row:
            rows.append(row)
        return rows

    def _arrange(self, rect, place):
        m = self.contentsMargins()
        left = rect.x() + m.left()
        right = rect.x() + rect.width() - m.right()
        y = rect.y() + m.top()
        last = self._items[-1] if self._items else None
        for row in self.rows(rect.width()):
            hints = [item.sizeHint() for item in row]
            height = max(hint.height() for hint in hints)
            capacity = sum(self._extra_width.get(item, 0) for item in row)
            spare = right - left - sum(hint.width() for hint in hints) - self._hspacing * (len(row) - 1)
            available = min(capacity, max(0, spare))
            x = left
            for item, hint in zip(row, hints):
                width = hint.width()
                if capacity:
                    width += available * self._extra_width.get(item, 0) // capacity
                if item is last:
                    x = max(x, right - width)
                if place:
                    item.setGeometry(QtCore.QRect(
                        x, y + (height - hint.height()) // 2, width, hint.height()))
                x += width + self._hspacing
            y += height + self._vspacing
        return y - self._vspacing + m.bottom() - rect.y()


class StatusLabel(QtWidgets.QLabel):
    """Start at a compact width and elide only after the row is laid out."""
    def __init__(self, width, maximum, elide=QtCore.Qt.ElideMiddle):
        super().__init__()
        self.full_text = ""
        self._elide = elide
        self.setMinimumWidth(width)
        self.setMaximumWidth(maximum)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        self.setProperty("quiet", True)
        self.setTextFormat(QtCore.Qt.PlainText)

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(self.minimumWidth())
        return size

    def minimumSizeHint(self):
        return self.sizeHint()

    def setText(self, text):
        self.full_text = text
        self._show_text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._show_text()

    def _show_text(self):
        shown = self.fontMetrics().elidedText(self.full_text, self._elide, self.width())
        self.setToolTip(self.full_text if shown != self.full_text else "")
        if self.text() != shown:
            super().setText(shown)


class LevelMeter(QtWidgets.QWidget):
    """A small bar beside the volume slider: how loud what the app is
    sending to the sound card is right now. It answers "is the app making
    sound?" without ears: if the bar moves and nothing is heard, the sound
    is being lost after the app (the wrong output device, the system's
    volume), and if it does not move, nothing is being played.

    The scale is decibels, from FLOOR_DB (empty) to full scale (full), so
    quiet playing still shows."""
    FLOOR_DB = -60.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(42, 12)
        self._lit = 0                    # pixels of the bar that are lit
        self.set_output("")

    def fraction(self, amplitude):
        """Where a peak of `amplitude` (0..1) sits along the bar, 0..1."""
        if amplitude <= 0.0:
            return 0.0
        db = 20.0 * math.log10(amplitude)
        return min(1.0, max(0.0, 1.0 - db / self.FLOOR_DB))

    def set_level(self, amplitude):
        lit = int(round(self.fraction(amplitude) * (self.width() - 2)))
        if lit != self._lit:             # repaint only when it shows something new
            self._lit = lit
            self.update()

    def lit(self):
        """How much of the bar is lit, 0..1."""
        return self._lit / max(1, self.width() - 2)

    def set_output(self, device, working=True):
        """Say in the hover text where the sound is going. `working` is
        False when there is no audio output at all."""
        if not working:
            self.setToolTip("No audio output: nothing is being sent to a sound card.")
            return
        where = f'"{device}"' if device else "the sound card"
        self.setToolTip(
            f"Output level: what synthet-adc is sending to {where} right now.\n"
            "If this moves and you hear nothing, the sound is leaving the app: "
            "check that this is the device you listen on, and its volume, in "
            "your system's sound settings.")

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        r = self.rect().adjusted(0, 0, -1, -1)
        p.setPen(QtGui.QColor(EDGE))
        p.setBrush(QtGui.QColor(PANEL))
        p.drawRect(r)
        if self._lit:
            p.fillRect(QtCore.QRect(1, 1, self._lit, r.height() - 1),
                       QtGui.QColor(MINT))


def _group(*widgets):
    """Widgets that stay together when the bar wraps."""
    box = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(5)
    for w in widgets:
        lay.addWidget(w)
    return box


def _chip_style(color):
    """Stylesheet for a pick-one button (a lane, a synth) in `color`: dark
    with coloured text, and filled with the colour when it is the one picked.
    Dark like the editor, so a lane's colour reads as its curve does there."""
    c = color
    return (f"QPushButton{{color:{c.name()}; background:{PANEL}; "
            f"border:1px solid {c.darker(185).name()}; border-radius:4px; padding:3px 6px;}}"
            f"QPushButton:hover{{border-color:{c.name()};}}"
            f"QPushButton:checked{{color:{PANEL}; background:{c.name()}; "
            f"border-color:{c.name()};}}")


def _keys_stay_with_the_surface(bar):
    """Nothing in a bar may take the keyboard. The keyboard plays the
    instrument, so it has to stay with the play surface: a button that took
    it when clicked would be pressed again by Space instead of the strings
    being strummed, and the mode list would swallow the keys that pluck."""
    for kind in (QtWidgets.QAbstractButton, QtWidgets.QComboBox,
                 QtWidgets.QAbstractSlider):
        for control in bar.findChildren(kind):
            control.setFocusPolicy(QtCore.Qt.NoFocus)


class FxBar(QtWidgets.QWidget):
    """The strip between the play surface and the envelope editor: what
    shapes the sound over time. Pick the envelope lane to edit (each button
    is the colour of its curve), loop the envelopes, open the FX panel.
    Only the lanes the current synth uses have a button."""
    playToggled = QtCore.Signal(bool)
    laneChanged = QtCore.Signal(str)
    fxRequested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.btnPlay = QtWidgets.QPushButton("▶ Play")
        self.btnPlay.setCheckable(True)
        self.btnPlay.setAccessibleName("Play envelope loop")
        self.btnPlay.setToolTip("Loop the playhead over the envelopes below, "
                                "so the drawn curves drive the sound")
        self.btnPlay.toggled.connect(self.playToggled.emit)

        self.lanes = {}                          # lane name -> its button
        self._idle = set()
        pick = QtWidgets.QButtonGroup(self)
        pick.setExclusive(True)
        for name in LANE_NAMES:
            b = QtWidgets.QPushButton(name)
            b.setCheckable(True)
            b.setStyleSheet(_chip_style(LANE_COLORS[name]))
            b.setToolTip(LANE_TIPS.get(name, ""))
            b.clicked.connect(lambda _checked=False, n=name: self.laneChanged.emit(n))
            pick.addButton(b)
            self.lanes[name] = b
        self.lanes[LANE_NAMES[0]].setChecked(True)

        self.btnFx = QtWidgets.QPushButton("FX…")
        self.btnFx.setToolTip("Effect settings. The panel stays open while you play.")
        self.btnFx.clicked.connect(self.fxRequested.emit)

        self.wrap = WrapLayout(self, hspacing=8)
        self.wrap.setContentsMargins(6, 2, 6, 2)
        self.wrap.addWidget(_group(QtWidgets.QLabel("Envelope"), self.btnPlay))
        self.wrap.addWidget(_group(*self.lanes.values()))
        self.wrap.addWidget(_group(self.btnFx))
        _keys_stay_with_the_surface(self)

    def lane(self):
        """Name of the selected lane."""
        return next(name for name, b in self.lanes.items() if b.isChecked())

    def set_lane(self, name):
        """Show a lane as selected without emitting laneChanged."""
        if name in self.lanes:
            self.lanes[name].setChecked(True)

    def shown_lanes(self):
        return [name for name in self.lanes if name not in self._idle]

    def set_idle_lanes(self, names):
        """Take away the buttons of lanes the current synth does not use, so
        only real options are on show. If the selected lane is one of them,
        the first lane left is selected instead (and laneChanged says so)."""
        self._idle = set(names) & set(self.lanes)
        for name, b in self.lanes.items():
            b.setVisible(name not in self._idle)
        if self.lane() in self._idle and self.shown_lanes():
            first = self.shown_lanes()[0]
            self.lanes[first].setChecked(True)
            self.laneChanged.emit(first)
        self.wrap.invalidate()


class ControlBar(QtWidgets.QWidget):
    recordToggled = QtCore.Signal(bool)
    saveRequested = QtCore.Signal()
    loadRequested = QtCore.Signal()
    modeChanged = QtCore.Signal(str)            # Mode.name
    synthChanged = QtCore.Signal(str)           # voice bank name
    warbleToggled = QtCore.Signal(bool)
    muteToggled = QtCore.Signal(bool)
    volumeChanged = QtCore.Signal(int)          # master volume, 0..100
    snapToggled = QtCore.Signal(bool)
    ringToggled = QtCore.Signal(bool)
    settingsRequested = QtCore.Signal()
    tuningRequested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)

        self.btnRec = QtWidgets.QPushButton("● Rec"); self.btnRec.setCheckable(True)
        self.btnRec.setObjectName("record")
        self.btnRec.setToolTip("Record what you play to a WAV in Music/synthet-adc")
        self.btnRec.toggled.connect(self.recordToggled.emit)

        # Emergency kill switch. Red when engaged; also bound to Esc in app.py.
        self.btnMute = QtWidgets.QPushButton("🔇 Mute"); self.btnMute.setCheckable(True)
        self.btnMute.setObjectName("mute")
        self.btnMute.setToolTip("Kill every sound at once (Esc). Nothing that was "
                                "ringing comes back when you unmute.")
        self.btnMute.toggled.connect(self.muteToggled.emit)

        # Master volume. Starts at DEFAULT_MASTER_PERCENT; app.py restores the
        # player's own level if one was saved.
        self.volume = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setFixedWidth(64)
        # No keyboard focus: with focus, End would jump it to full volume and
        # the playing keys would stop reaching the surface.
        self.volume.setFocusPolicy(QtCore.Qt.NoFocus)
        self.volume.valueChanged.connect(self._on_volume)
        self.set_volume_display(DEFAULT_MASTER_PERCENT)
        # What is going out to the sound card; app.py keeps it up to date.
        self.level = LevelMeter()

        self.mode = QtWidgets.QComboBox()
        self.mode.setAccessibleName("Playing mode")
        for m in Mode:
            self.mode.addItem(MODE_LABELS[m] + EXPERIMENTAL.get(m, ""), m.name)
        self.mode.setToolTip(
            "What the mouse and the keyboard each do.\n"
            "Mouse strums. The keyboard picks the chord.\n"
            "Mouse bends pitch. The keyboard plucks.\n"
            "Tablet pitch (experimental). The mouse strums and the keyboard damps.\n"
            "The tablet pen did not work on the hardware tried so far.\n"
            "F1 lists every control.")
        self.mode.currentIndexChanged.connect(
            lambda _i: self.modeChanged.emit(self.mode.currentData()))

        # One button per synth, the most distinctive first.
        self.synths = {}                         # engine name -> its button
        pick = QtWidgets.QButtonGroup(self)
        pick.setExclusive(True)
        for name, label, tip in SYNTH_BUTTONS:
            b = QtWidgets.QPushButton(label)
            b.setCheckable(True)
            b.setStyleSheet(_chip_style(SYNTH_COLOR))
            b.setToolTip(tip)
            b.setFocusPolicy(QtCore.Qt.NoFocus)
            b.clicked.connect(lambda _checked=False, n=name: self.synthChanged.emit(n))
            pick.addButton(b)
            self.synths[name] = b
        self.synths[DEFAULT_SYNTH].setChecked(True)

        self.warble = QtWidgets.QCheckBox("Warble")
        self.warble.setToolTip("Modulo Koto and Bitstring: C64-style arpeggio "
                               "flicker of the string lengths, following the "
                               "chord quality")
        self.warble.toggled.connect(self.warbleToggled.emit)

        self.btnTuning = QtWidgets.QPushButton("Tuning…")
        self.btnTuning.setToolTip("Set each open string's pitch (independent of "
                                  "chord fretting) — tune it like a guitar")
        self.btnTuning.clicked.connect(self.tuningRequested.emit)

        self.snap = QtWidgets.QCheckBox("Snap")
        self.snap.setToolTip("In either pitch-bend mode, bends land on in-tune "
                             "semitones (off = continuous, microtonal)")
        self.snap.toggled.connect(self.snapToggled.emit)

        self.ring = QtWidgets.QCheckBox("Ring")
        self.ring.setToolTip("Lay the strings out as the circle of fifths while the mouse "
                             "strums:\ntwelve sides, one per key. Reach across a side to "
                             "strum its chord,\nmove through the middle to change chord, "
                             "hold Shift for the relative minors.")
        self.ring.setFocusPolicy(QtCore.Qt.NoFocus)
        self.ring.toggled.connect(self.ringToggled.emit)

        self.btnSettings = QtWidgets.QPushButton("⚙ Settings")
        self.btnSettings.setToolTip("Settings and Help, including First Steps and the demo")
        self.btnSettings.clicked.connect(self.settingsRequested.emit)

        self.btnSave = QtWidgets.QPushButton("Save…")
        self.btnLoad = QtWidgets.QPushButton("Load…")
        for button in (self.btnSettings, self.btnSave, self.btnLoad):
            button.setProperty("fileAction", True)
        self.btnSave.setToolTip("Save a session: mode, synth, tuning, envelopes "
                                "and FX settings")
        self.btnLoad.setToolTip("Load a saved session, or play a MIDI file or a demo")
        self.btnSave.clicked.connect(self.saveRequested.emit)
        self.btnLoad.clicked.connect(self.loadRequested.emit)

        self.output = StatusLabel(116, 320, QtCore.Qt.ElideRight)
        self.status = StatusLabel(90, 380)
        wordmark = QtWidgets.QLabel("synthet-adc")
        wordmark.setObjectName("wordmark")
        file_hint = QtWidgets.QLabel("MIDI/demo")
        file_hint.setProperty("quiet", True)

        # Groups stay whole; the bar wraps between them when the window is
        # narrow. The last group sits at the right-hand edge.
        self.wrap = WrapLayout(self, hspacing=8)
        self.wrap.setContentsMargins(6, 4, 6, 4)
        label = QtWidgets.QLabel
        self.wrap.addWidget(_group(wordmark, self.output),
                            extra_width=self.output.maximumWidth() - self.output.minimumWidth())
        self.wrap.addWidget(_group(self.btnRec, self.btnMute, label("Vol:"), self.volume, self.level))
        self.wrap.addWidget(_group(self.mode, self.ring, self.snap))
        self.wrap.addWidget(_group(*self.synths.values()))
        self.wrap.addWidget(_group(self.warble, self.btnTuning))
        self.wrap.addWidget(_group(self.status, self.btnSettings, self.btnSave, self.btnLoad, file_hint),
                            extra_width=self.status.maximumWidth() - self.status.minimumWidth())
        _keys_stay_with_the_surface(self)

    def _volume_tip(self, percent: int):
        level = "silent" if percent <= 0 else f"{master_db(percent):+.0f} dB"
        self.volume.setToolTip(f"Output volume: {percent}% ({level}). "
                               "Applies after everything else, so nothing "
                               "plays louder than this. A change fades in "
                               "over a few milliseconds.")

    def _on_volume(self, percent: int):
        self._volume_tip(percent)
        self.volumeChanged.emit(percent)

    def set_volume_display(self, percent: int):
        """Show a volume that came from elsewhere (the saved setting) without
        re-emitting volumeChanged."""
        self.volume.blockSignals(True)
        self.volume.setValue(int(percent))
        self.volume.blockSignals(False)
        self._volume_tip(self.volume.value())

    def set_rec_display(self, on: bool):
        """Show Rec as on or off without emitting recordToggled (the app
        stopped the recording itself, or would not start one)."""
        self.btnRec.blockSignals(True)
        self.btnRec.setChecked(bool(on))
        self.btnRec.blockSignals(False)

    def set_mode_display(self, mode: Mode):
        """Reflect a mode change that came from elsewhere (e.g. MIDI) without
        re-emitting modeChanged."""
        self.mode.blockSignals(True)
        idx = self.mode.findData(mode.name)
        if idx >= 0:
            self.mode.setCurrentIndex(idx)
        self.mode.blockSignals(False)

    def set_synth_display(self, name: str):
        """Reflect a synth change from elsewhere (e.g. session load) without
        re-emitting synthChanged."""
        if name in self.synths:
            self.synths[name].setChecked(True)     # setChecked does not emit clicked

    def synth_name(self):
        """Engine name of the synth whose button is down."""
        return next(name for name, b in self.synths.items() if b.isChecked())

    def set_warble_available(self, available: bool):
        """Warble is only shown for a synth that has it."""
        self.warble.setVisible(bool(available))
        self.wrap.invalidate()

    def set_warble_display(self, on: bool):
        self.warble.blockSignals(True)
        self.warble.setChecked(bool(on))
        self.warble.blockSignals(False)

    def set_ring_display(self, on: bool):
        self.ring.blockSignals(True)
        self.ring.setChecked(bool(on))
        self.ring.blockSignals(False)

    def set_snap_display(self, on: bool):
        self.snap.blockSignals(True)
        self.snap.setChecked(bool(on))
        self.snap.blockSignals(False)


def _keys_hint(mode: Mode, keymap):
    """The keys worth knowing in this mode, as they are bound now: the same
    line three times, from the fullest to the shortest. The panel shows the
    first that fits under the strings. (Someone who skips the first steps
    is otherwise never shown that there are chord keys.)"""
    def keys(prefix):
        return " ".join(keymap.keys(prefix))

    parts = []                          # (said in full, said short)
    if mode is Mode.MOUSE_PITCH:
        if keys("pluck_"):
            parts.append((f"{keys('pluck_')} pluck one string", f"{keys('pluck_')} pluck"))
    elif mode is Mode.MOUSE_STRUM:
        if keys("pick_"):
            parts.append((f"{keys('pick_')} pluck one string", f"{keys('pick_')} pluck"))
        if keys("root_"):
            parts.append((f"{keys('root_')} choose a chord", f"{keys('root_')} chords"))
    else:
        # The tablet mode is not ready, and the panel says so, not only
        # the Mode list.
        parts.append(("Experimental: the tablet bends, the mouse strums", "Experimental"))
    stop = keymap.key("choke")
    if stop:
        parts.append((f"{stop} stops the strings", f"{stop} stops"))
    return [" \u00b7 ".join([full for full, _ in parts] + ["F1 all controls"]),
            " \u00b7 ".join([short for _, short in parts] + ["F1 controls"]),
            "F1  Controls"]


def _mode_hint(mode: Mode, keymap, hover=True, muted=False) -> str:
    """One immediately playable gesture for the current mode."""
    if muted:
        return "Muted · Press Esc to unmute"
    if mode is Mode.MOUSE_PITCH:
        pluck = keymap.key("pluck_1")
        return (f"Press {pluck} to play · Drag left or right to bend" if pluck
                else "Drag left or right to bend")
    if hover:
        return "Move across the strings to play"
    return "Hold the left button and drag across the strings"


_NOT_A_KEY = (QtCore.Qt.Key_Shift, QtCore.Qt.Key_Control, QtCore.Qt.Key_Alt,
              QtCore.Qt.Key_AltGr, QtCore.Qt.Key_Meta, QtCore.Qt.Key_CapsLock,
              QtCore.Qt.Key_NumLock, QtCore.Qt.Key_ScrollLock, QtCore.Qt.Key_unknown)


def is_key_name(name) -> bool:
    """Whether `name` is what key_name() gives for some key. Used on saved
    bindings: one that names no key ("Banana"), or names a key the way the
    app never writes it ("tab" for "Tab"), would leave its action on a key
    that cannot be pressed."""
    if not isinstance(name, str) or not name:
        return False
    if len(name) == 1:
        return name.isprintable() and not name.isspace()
    keys = QtGui.QKeySequence.fromString(name)
    return (keys.count() == 1 and keys.toString() == name
            and keys[0].keyboardModifiers() == QtCore.Qt.NoModifier)


def key_name(ev) -> str:
    """The name of the key in a key event, as the key map stores it and the
    Controls window shows it: "A", "3", "Space", "Up", "F5". A key that types
    a character is named by that character, so a binding follows the
    keyboard layout; other keys take Qt's name. "" for a bare modifier."""
    key = ev.key()
    if key in _NOT_A_KEY or key == 0:
        return ""
    if key == QtCore.Qt.Key_Space:
        return "Space"
    text = ev.text()
    if len(text) == 1 and text.isprintable() and not text.isspace():
        return typed_key(text)
    return QtGui.QKeySequence(key).toString()
