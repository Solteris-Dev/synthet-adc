# input_router.py
"""Ask 1: the keyboard / pointer articulation matrix.

Two articulation *roles* — STRUM (attack/picking) and PITCH (fretting) — are
mapped onto input *devices* by a switchable `Mode`. The keyboard is always the
counterpart of whatever the pointer is doing:

    Mode            pointer (mouse / tablet)     keyboard
    -----------------------------------------------------------------
    MOUSE_STRUM     strum (drag across strings)  pitch  (pick chord/root)
    MOUSE_PITCH     pitch (x -> continuous glide) strum  ("less analog": keys pluck)
    DUAL_ANALOG     tablet=pitch, mouse=strum     AUX (TBD placeholder)

The mode can be flipped from the UI or from a separate IO device (MIDI) — see
`app.py`, which lets a MIDI note/CC call `set_mode`.

The router is pure logic: it receives normalised device events from the GUI
surface and calls the audio engine. It holds no Qt types.
"""
from enum import Enum

from . import keymap as km
from . import ring as ring_of_fifths
from .synth import MAJOR_SCALE

_NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _note_name(midi: int) -> str:
    return f"{_NOTE_NAMES[int(midi) % 12]}{int(midi) // 12 - 1}"


# Semitones the surface can span in mouse-pitch mode: the least and the most
# that Settings offers, and that a loaded session may ask for.
PITCH_RANGE_LIMITS = (2.0, 48.0)

# A click on a string plucks it. A click has no speed to take a strength
# from, so it gets this one: well above a slow sweep's (0.25), and clean on
# the Modulo Koto like a key press. `CLICK_REACH` is how far from a string's
# line a click still counts as on it, as a fraction of the gap between two
# strings: at 0.25, half of the surface is "on a string" and half is between
# them. Both are first guesses, to be set by feel.
CLICK_VELOCITY = 0.6
CLICK_REACH = 0.25


class Mode(Enum):
    MOUSE_STRUM = "mouse=strum, keyboard=pitch"
    MOUSE_PITCH = "mouse=pitch, keyboard=strum"
    DUAL_ANALOG = "tablet=pitch, mouse=strum, keyboard=aux(TBD)"

MODE_LABELS = {
    Mode.MOUSE_STRUM: "Mouse strums",
    Mode.MOUSE_PITCH: "Mouse bends pitch",
    Mode.DUAL_ANALOG: "Tablet pitch",
}


class Role(Enum):
    STRUM = "strum"
    PITCH = "pitch"
    AUX = "aux"


# Which part of the key map (keymap.py) the keyboard plays from, by its role.
# (The controls that are the same in every mode are found from any of them.)
_CONTEXT = {Role.PITCH: km.PITCH, Role.STRUM: km.STRUM, Role.AUX: km.AUX}


class InputRouter:
    def __init__(self, engine, n_strings=6, pitch_range=24.0, root_octave=48,
                 keymap=None):
        self.engine = engine
        self.keymap = keymap or km.KeyMap()   # which key does what; see keymap.py
        self.n = n_strings
        self.pitch_range = pitch_range     # semitones swept across the surface (mouse-pitch)
        self.root = root_octave            # MIDI root for the keyboard pitch row (C3)
        self.quality = "maj"
        self._chord_root = None            # the chord last fretted from the keys, if any

        self.snap = False                  # quantise mouse-pitch to semitones?
        self.current_bend = 0.0            # last applied bend, for the UI marker
        self.hover_strum = True            # MOUSE_STRUM: strum on hover vs. click-drag

        self.mode = Mode.MOUSE_STRUM
        self.on_mode_change = None         # optional callback(Mode) for the UI
        self.on_strum = None               # optional callback(string, velocity) for visuals
        self.on_pitch = None               # optional callback(label:str) for visuals
        # Optional callback(kind, string) for a guide (see firststeps.py):
        # what the player has just done. A pluck says how it was made
        # ("sweep", "click", "key", or "all" for every string at once) and
        # which string; "chord", "open" and "choke" have no string.
        self.on_played = None
        # Last vertical position (0..1) of each analog device, to detect a
        # string's line being crossed. None = no gesture in progress.
        self._last_y = {"mouse": None, "tablet": None}
        self._snarling = False             # the snarl key is down
        self._by_hand = False              # only the snarl key snarls (either of these:)
        self._shift_snarls = False         # Shift is down, off the Ring
        self._caps = False                 # Caps Lock is on
        self.bend_into = False             # Alt is down: chord changes bend in
        # The ring of fifths (ring.py): the strings laid out as twelve
        # panels, one per key, while the mouse strums. Shift then plays each
        # panel's relative minor instead of snarling by hand.
        self.ring = False
        self.relative_minor = False        # Shift is down, in the ring
        self.ring_panel = None             # the panel last strummed, for the surface
        self._held = None                  # (root pitch class, type) fretted, or None
        self._chord_quality = None         # the type of the chord last fretted

    # -- pitch options ----------------------------------------------------
    def set_snap(self, on: bool):
        """Toggle snapping mouse-pitch bends to in-tune semitones."""
        self.snap = bool(on)

    def reset_pitch(self):
        """Return the bend to zero (bound to right-click in MOUSE_PITCH)."""
        self.current_bend = 0.0
        self.engine.set_bend(0.0)
        if self.on_pitch:
            self.on_pitch("reset · 0.0 st")

    # -- mode -------------------------------------------------------------
    def set_mode(self, mode: Mode):
        if isinstance(mode, str):
            mode = Mode[mode]
        self.mode = mode
        self._last_y = {"mouse": None, "tablet": None}
        if self.on_mode_change:
            self.on_mode_change(mode)

    def _fire_strum(self, string, vel, burst=True, how="sweep"):
        """Pluck a string. A pluck from the pointer has the force of the
        strum that made it; one from a key has none (`burst=False`), so on
        the Modulo Koto it is always the clean note. `how` is for whoever
        is listening to on_played."""
        if burst:
            self.engine.pluck(string, vel)
        else:
            self.engine.pluck(string, vel, burst=False)
        if self.on_strum:
            self.on_strum(string, vel)
        self._played(how, string)

    def _played(self, kind, string=None):
        if self.on_played:
            self.on_played(kind, string)

    def cycle_mode(self):
        order = list(Mode)
        self.set_mode(order[(order.index(self.mode) + 1) % len(order)])

    def role_of(self, device: str) -> Role:
        """Which articulation role a device currently performs."""
        if device in ("mouse", "tablet"):
            if self.mode is Mode.MOUSE_STRUM:
                return Role.STRUM
            if self.mode is Mode.MOUSE_PITCH:
                return Role.PITCH
            # DUAL_ANALOG: tablet frets, mouse strums.
            return Role.PITCH if device == "tablet" else Role.STRUM
        # keyboard is the counterpart of the pointer.
        if self.mode is Mode.MOUSE_STRUM:
            return Role.PITCH
        if self.mode is Mode.MOUSE_PITCH:
            return Role.STRUM
        return Role.AUX

    # -- pointer (analog) events -----------------------------------------
    def pointer_moved(self, device, nx, ny, speed):
        """nx, ny in 0..1 (top-left origin); speed in 0..1 (normalised)."""
        role = self.role_of(device)
        if role is Role.STRUM:
            self._strum_pointer(device, ny, speed)
        elif role is Role.PITCH:
            self._pitch_pointer(nx, ny)

    def pointer_released(self, device):
        self._last_y[device] = None

    def pointer_entered(self, device, nx, ny, speed=0.0):
        """The pointer has just come onto the strings, over the edge of the
        surface or out of a rest strip, at (nx, ny). Its gesture starts here.

        If it came in exactly on a string's line it has arrived on that
        string, so the string is plucked. (Taken only as the start of a
        gesture, the next move would count as leaving the line, and the
        string would be passed over in silence.)"""
        self._last_y[device] = None
        if self.role_of(device) is not Role.STRUM:
            return
        for s in range(self.n):
            if self.string_y(s) == ny:
                self._fire_strum(s, max(0.25, min(1.0, speed)))
        self._last_y[device] = ny

    def pointer_pressed(self, device, ny):
        """The button went down at height `ny` (0..1) on the strings. While
        this device strums, a press on a string plucks that string; returns
        the string, or None when nothing was plucked (the press was between
        two strings, or the device is bending the pitch).

        The gesture then starts from the string's own line, so moving on
        from the click in either direction does not pluck the string again."""
        if self.role_of(device) is not Role.STRUM:
            return None
        string = min(range(self.n), key=lambda s: abs(self.string_y(s) - ny))
        if abs(self.string_y(string) - ny) > CLICK_REACH / self.n:
            return None
        self._fire_strum(string, CLICK_VELOCITY, burst=False, how="click")
        self._last_y[device] = self.string_y(string)
        return string

    def string_y(self, string):
        """Where a string sits on the surface, from 0 (top) to 1 (bottom).
        The surface draws the strings here and strums fire here, so a string
        sounds when the pointer reaches the line you can see."""
        return (string + 0.5) / self.n

    def _strum_pointer(self, device, ny, speed):
        """Moving the pointer across a string's line plucks it.

        The first position after a release (or on entering the surface) only
        sets where the gesture starts. Arriving on a line plucks it; moving
        off a line the pointer was resting on does not pluck it again."""
        prev = self._last_y[device]
        self._last_y[device] = ny
        if prev is None or prev == ny:
            return
        if ny > prev:                          # moving down the strings
            crossed = [s for s in range(self.n) if prev < self.string_y(s) <= ny]
        else:                                  # moving up, nearest string first
            crossed = [s for s in reversed(range(self.n))
                       if ny <= self.string_y(s) < prev]
        vel = max(0.25, min(1.0, speed))       # faster drag -> louder pluck
        for s in crossed:
            self._fire_strum(s, vel)

    def _pitch_pointer(self, nx, ny):
        """x -> pitch bend across `pitch_range` semitones (theremin-like).
        With snap on, lands on in-tune semitones; otherwise continuous."""
        semis = (nx - 0.5) * self.pitch_range
        if self.snap:
            semis = float(round(semis))
        self.current_bend = semis
        self.engine.set_bend(semis)
        if self.on_pitch:
            note = _note_name(self.root + int(round(semis)))
            self.on_pitch(f"{semis:+.2f} st → {note}")

    # -- keyboard (discrete) events --------------------------------------
    def key_pressed(self, key: str):
        """A key went down. `key` is its name ("A", "Space", "Up") or the
        plain character typed ("a", " "). What it does comes from the key
        map, in the part that belongs to the keyboard's current role."""
        action = self.keymap.action(_CONTEXT[self.role_of("keyboard")], key)
        if action is not None:
            self.do(action)
        return action

    def key_released(self, key: str):
        """A key came up. Notes ring out and die away by themselves, so only
        a key that does something for as long as it is held (the snarl key)
        has anything to end. Returns what the key is for, or None."""
        action = self.keymap.action(_CONTEXT[self.role_of("keyboard")], key)
        if action == "snarl":
            self.release_held()
        return action

    def knows(self, key: str) -> bool:
        """Whether `key` does anything in the current mode."""
        return self.keymap.action(_CONTEXT[self.role_of("keyboard")], key) is not None

    # -- the ring of fifths ----------------------------------------------
    @property
    def ring_in_use(self) -> bool:
        """Whether the mouse strums the ring now: the ring is chosen and the
        mouse is the strumming hand."""
        return bool(self.ring) and self.role_of("mouse") is Role.STRUM

    def ring_pluck(self, panel, string, vel, burst=True, how="sweep"):
        """A string of a ring panel was crossed (or clicked). The strings
        are fretted to the panel's chord first, if they hold another, and
        then the string is plucked."""
        root, quality = ring_of_fifths.panel_chord(panel, self.relative_minor, self.quality)
        if self._held != (root, quality):
            self._fret(self.root + root, quality,
                       name=ring_of_fifths.panel_name(panel, self.relative_minor, self.quality))
        self.ring_panel = panel
        self._fire_strum(string, max(0.25, min(1.0, vel)) if burst else vel,
                         burst=burst, how=how)

    @property
    def chord_quality(self):
        """The type of the chord fretted now, or None if none is. Usually
        the keyboard's `quality`, but a relative minor from the ring is
        minor whatever that is."""
        return self._chord_quality

    def forget_chord(self):
        """Something other than the router has changed what the strings
        hold (the Tuning window, a demo putting things back): the next ring
        strum frets its chord again, whatever was fretted before."""
        self._held = None

    def shift(self, on: bool, ring=None):
        """Shift went down (True) or came up. In the ring it turns each
        panel into its relative minor; anywhere else only the snarl key
        snarls while it is down (see snarl_by_hand). `ring` says whether the
        ring is what the player sees now (the surface knows: it shows the
        straight strings while a guide is up); left out, whether it is in
        use."""
        on = bool(on)
        if self.ring_in_use if ring is None else ring:
            self.snarl_by_hand(False)
            self.relative_minor = on
        else:
            self.relative_minor = False
            self.snarl_by_hand(on)

    @property
    def snarl_is_by_hand(self) -> bool:
        """Whether only the snarl key snarls now: Shift is held (off the
        Ring) or Caps Lock is on. The surface shows it."""
        return self._by_hand

    def snarl_by_hand(self, on: bool):
        """Shift went down (True) or came up. While it is down the koto
        snarls only from the snarl key, however hard it is played: with the
        key, that is the snarl entirely in the player's hands."""
        self._shift_snarls = bool(on)
        self._update_by_hand()

    def caps_lock(self, on: bool):
        """Caps Lock is on (True) or off: the same as holding Shift for the
        snarl, latched, and on the Ring as well, where Shift plays the
        relative minors. Its light says which way it is set."""
        self._caps = bool(on)
        self._update_by_hand()

    def _update_by_hand(self):
        on = self._shift_snarls or self._caps
        if on != self._by_hand:
            self._by_hand = on
            self.engine.snarl_by_hand(on)

    def release_held(self):
        """End whatever a held key was doing. Called when the key comes up,
        and by the surface when it can no longer know that it has (the
        window lost the keyboard while the key was down)."""
        if self._snarling:
            self._snarling = False
            self.engine.snarl(False)

    def _fret(self, root, quality=None, name=None):
        """Fret the chord on `root`, of the current type unless `quality`
        says another. `name` is what the readout calls it, if not the
        root's name and the type."""
        quality = quality or self.quality
        self._chord_root = root
        self._chord_quality = quality
        self._held = (int(root) % 12, quality)
        self.current_bend = 0.0            # keyboard pitch is discrete, not bent
        self.engine.set_bend(0.0)
        # Strings that are ringing ring on with the note they have, and
        # each takes its new note when it is next plucked. With Alt held
        # they bend into the new chord at once, which is what every chord
        # change did before.
        self.engine.set_chord(root, quality, ring_out=not self.bend_into)
        self._played("chord")
        if self.on_pitch:
            # Named without an octave: the chord's shape is held on the
            # strings as they are tuned, so its notes come where the tuning
            # puts them. (In a tuning other than standard the name is the
            # shape's, and not always the name of what sounds.)
            self.on_pitch(name or f"{_NOTE_NAMES[int(root) % 12]} {quality}")

    def do(self, action):
        """Carry out one keyboard action from the key map."""
        kind, _, arg = action.partition("_")
        if kind == "quality":
            # The chord type, and it acts at once, like a chord key: the
            # chord that is fretted becomes that type. (It used to wait for
            # the next chord key, so it took two presses to hear it.) With
            # no chord fretted yet it is the chord on the first note of the
            # scale, so that the key always does something.
            self.quality = arg
            self._fret(self._chord_root if self._chord_root is not None else self.root)
        elif kind == "root":                   # a chord on a note of the scale
            degree = int(arg) - 1
            self._fret(self.root + MAJOR_SCALE[degree % len(MAJOR_SCALE)])
        elif action == "open":                 # let go of the chord
            self._chord_root = None
            self._chord_quality = None
            self._held = None
            self.current_bend = 0.0
            self.engine.set_bend(0.0)
            self.engine.open_strings(ring_out=not self.bend_into)
            self._played("open")
            if self.on_pitch:
                self.on_pitch("open strings")
        elif kind in ("pluck", "pick"):        # "less analog" strumming; "pick"
            #                                    is the same while the mouse strums
            string = int(arg) - 1
            if string < self.n:
                self._fire_strum(string, 0.9, burst=False, how="key")
        elif action == "strum_all":
            for s in range(self.n):
                self._fire_strum(s, 0.85, burst=False, how="all")
        elif action == "choke":
            # The damping hand, in every mode. On the Modulo Koto this is
            # quantum evaporation, a terraced staircase release. (Held, the
            # same key mutes: the surface times that, see muteHeld there.)
            self.engine.damp_all()
            self._played("choke")
        elif action == "snarl":
            # The koto snarls for as long as this key is held; key_released
            # ends it.
            if not self._snarling:
                self._snarling = True
                self.engine.snarl(True)
