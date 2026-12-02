# keymap.py
"""Every control in one table.

The router plays from it, the Controls window lists it and changes it, and
the hint line on the play surface is written from it, so the three cannot
disagree with one another.

What the keyboard does depends on the mode, because the keyboard is always
the counterpart of the pointer: it picks chords while the mouse strums and
plucks while the mouse bends the pitch. Each of those is a "context" here,
and a key may be used once per context, so 1 can pluck a string in one mode
and do something else in another. A few controls are the same in every mode
(choking the strings, the snarl key, strumming all the strings): those are
in the context ALL, and their keys are theirs in every mode.

Keys are named as the Controls window shows them: "A", "3", "Space", "Up",
"F5". Pure Python, no Qt.
"""
import re

PITCH, STRUM, AUX, ALL = "pitch", "strum", "aux", "all"

# context: (the mode it belongs to, what the keyboard is for in that mode)
CONTEXTS = {
    PITCH: ("MOUSE_STRUM", "The mouse strums and the keyboard picks the chord"),
    STRUM: ("MOUSE_PITCH", "The mouse bends the pitch and the keyboard plucks"),
    AUX: ("DUAL_ANALOG", "Experimental. The tablet bends and the mouse strums"),
    ALL: ("Every", "These keys do the same in all three modes"),
}

QUALITIES = (("maj", "Major"), ("min", "Minor"), ("7", "Dominant 7th"),
             ("maj7", "Major 7th"), ("sus4", "Suspended 4th"), ("5", "Fifths only"))

# (action, what it does, context, default key). The action's name is what the
# router acts on: "root_3" is the chord on the third note of the scale,
# "quality_min" switches to minor chords, "pluck_2" plucks the second string.
# The controls for every mode come first: when saved keys clash, the earlier
# control in this table keeps the key.
ACTIONS = tuple(
    [("choke", "Choke the strings (hold: mute; muted: unmute)", ALL, "Space"),
     ("snarl", "Snarl for as long as it is held (Modulo Koto)", ALL, "`"),
     ("strum_all", "Strum all the strings", ALL, "7")]
    + [(f"root_{n}", f"Chord on note {n} of the scale", PITCH, key)
       for n, key in enumerate("ASDFGHJK", start=1)]
    + [(f"quality_{name}", f"{label} chords", PITCH, key)
       for (name, label), key in zip(QUALITIES, "QWERTY")]
    + [("open", "Open strings: let go of the chord", PITCH, "L")]
    # The number keys pluck while the mouse strums too, so the keyboard can
    # always make a sound. A key belongs to one context, so these are actions
    # of their own ("pick", not "pluck") and can be given other keys.
    + [(f"pick_{n}", f"Pluck string {n}", PITCH, str(n)) for n in range(1, 7)]
    + [(f"pluck_{n}", f"Pluck string {n}", STRUM, str(n)) for n in range(1, 7)]
)
CONTEXT_OF = {action: context for action, _label, context, _key in ACTIONS}
LABEL_OF = {action: label for action, label, _context, _key in ACTIONS}
DEFAULT_KEYS = {action: key for action, _label, _context, key in ACTIONS}

# Controls that cannot be changed. They are listed in the Controls window so
# that it shows everything, and their keys cannot be given to anything else.
FIXED_KEYS = (
    ("Esc", "Mute or unmute. Muting kills every sound at once."),
    ("Caps Lock", "On: only the snarl key snarls (Modulo Koto)"),
    ("Shift, held", "Only the snarl key snarls; on the Ring, relative minors"),
    ("Alt, held", "Chord keys bend the ringing strings into the chord"),
    ("Ctrl+Z", "Undo the last envelope edit"),
    ("Ctrl+Shift+Z or Ctrl+Y", "Redo it"),
    ("F1", "Open the list of controls"),
)
# Shift is a control too (see FIXED_KEYS), so the playing keys have to go on
# working while it is held, though many of them then type something else:
# ` types ~ and 1 types !. Where the app has seen which key it is, it uses
# that; this table is for when it has not, and is the US layout's.
UNSHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))

# Tab is here because it moves between controls in every window, so it
# would never arrive as a key to play with.
RESERVED = ("Esc", "Escape", "F1", "Tab", "Backtab")

# What the pointer does, per context. Not changeable; shown for reference.
POINTER = {
    PITCH: (("Move the cursor across a string", "Pluck it. Faster is louder. "
             "(Settings can make this need a held button.)"),
            ("Click a string, with either button", "Pluck it, at a set strength"),
            ("The strips at the sides, when the window fills the screen",
             "Move without strumming")),
    STRUM: (("Drag left or right", "Bend the pitch of every string"),
            ("Right-click", "Put the bend back to zero")),
    AUX: (("Tablet pen, left or right", "Bend the pitch of every string"),
          ("Move the mouse across a string, or click one with either button",
           "Pluck it")),
    ALL: (),
}
ENVELOPE_POINTER = (
    ("Left-drag", "Draw the selected lane"),
    ("Right-click", "Reset the lane to the synth's default"),
    ("Right-drag", "Move the whole lane up or down"),
    ("Mouse wheel", "Make the loop longer or shorter (hold Ctrl for fine steps)"),
)


# What a key's name looks like when it is not a single character: a word of
# letters and digits, or a few of them ("Space", "Up", "F5", "PgDown",
# "Volume Up"). Anything else is not a name any keyboard event produces.
_KEY_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?: [A-Za-z0-9]+)*\Z")


def normalize_key(key):
    """A key as the table stores it. Accepts the names themselves and also
    plain typed characters: "w" -> "W", " " -> "Space". Anything that is not
    text (a number or a list from a damaged settings file) is no key: ""."""
    if not isinstance(key, str):
        return ""
    if key == " ":
        return "Space"
    if len(key) == 1:
        return typed_key(key)
    return key


def typed_key(char):
    """The name of the key that types `char`: the character, as a capital
    where its capital is one character too ("w" -> "W"). A few letters have
    no single capital (the capital of "ß" is "SS"); those keep their own
    form, so a key that types one character always has a one-character
    name, and the same one every time it is written or read."""
    upper = char.upper()
    return upper if len(upper) == 1 else char


def can_bind(key):
    """Whether a key may be given to an action: a real, single key that no
    fixed control uses. A combination ("Ctrl+Z") is not a single key."""
    if not isinstance(key, str) or not key or key in RESERVED:
        return False
    if len(key) == 1:
        return key.isprintable() and not key.isspace()
    return len(key) <= 24 and _KEY_WORD.match(key) is not None


def _clash(context, other):
    """Whether a key used in `context` and in `other` would have two jobs at
    once: the same context, or either of them the one for every mode."""
    return context == other or ALL in (context, other)


class KeyMap:
    def __init__(self, bindings=None, is_key=None):
        self._key = dict(DEFAULT_KEYS)
        if bindings:
            self.load(bindings, is_key)

    def key(self, action):
        """The key for an action, or "" if it has none."""
        return self._key.get(action, "")

    def action(self, context, key):
        """What `key` does in `context`, or None: a control of that mode, or
        one of those that are the same in every mode."""
        key = normalize_key(key)
        if not key:
            return None
        for action, bound in self._key.items():
            if bound == key and CONTEXT_OF[action] in (context, ALL):
                return action
        return None

    def _holders(self, action, key):
        """The other controls that have `key` where `action` would use it."""
        context = CONTEXT_OF[action]
        return [other for other, bound in self._key.items()
                if other != action and bound == key and _clash(context, CONTEXT_OF[other])]

    def bind(self, action, key):
        """Give `action` the key `key`. If another control had that key where
        this one is used, the two swap, so nothing is left without one.
        (A control for every mode can displace one in each mode; they all
        take its old key.) Returns the control displaced, the first of them
        if several, or None. Raises ValueError for a key that cannot be
        used, or when the swap is not possible: the displaced control would
        get a key that already does something else where it is used."""
        key = normalize_key(key)
        if action not in self._key:
            raise ValueError(f"no such control: {action}")
        if not can_bind(key):
            raise ValueError(f"{key or 'that key'} cannot be used for a control")
        old = self._key[action]
        if old == key:
            return None
        others = self._holders(action, key)
        for other in others:
            if old and any(a != action for a in self._holders(other, old)):
                raise ValueError(
                    f'{key} is the key for "{LABEL_OF[other]}", which cannot take '
                    f"{old} in exchange: {old} is used in another mode. "
                    f"Give one of the two a different key first.")
        for other in others:
            self._key[other] = old
        self._key[action] = key
        return others[0] if others else None

    def reset(self):
        self._key = dict(DEFAULT_KEYS)

    def is_default(self):
        return self._key == DEFAULT_KEYS

    def to_dict(self):
        return dict(self._key)

    def load(self, bindings, is_key=None):
        """Take saved bindings, all at once (one at a time, a saved swap of
        two keys would look like a clash half way through). Anything unknown
        or unusable is ignored and that action keeps its default. If two
        actions that are used together (in one context, or one of them in
        every mode) still end up on the same key, the later one in the table
        goes back to its default, or to no key if that is taken as well.
        This is also what brings an older saved file up to date: there Space
        strummed all the strings in one mode, and it is now the choke in
        every mode, so the strum goes to its new default.

        `is_key(name)` says whether a name of more than one character is a
        real key's name, exactly as the app writes it. This module cannot
        know that (it has no Qt), so the app passes Qt's answer; without it,
        any name of the right shape is taken. It matters because a binding
        to a key that does not exist ("Banana", or "tab" for "Tab") takes
        the action off the key that worked."""
        keys = dict(DEFAULT_KEYS)
        for action, key in (bindings.items() if isinstance(bindings, dict) else ()):
            key = normalize_key(key)
            if action in keys and can_bind(key) and (
                    is_key is None or len(key) == 1 or is_key(key)):
                keys[action] = key
        kept = []
        for action, _label, context, default in ACTIONS:
            if any(keys[a] == keys[action] and _clash(context, CONTEXT_OF[a]) for a in kept):
                in_use = {keys[a] for a in keys
                          if a != action and _clash(context, CONTEXT_OF[a])}
                keys[action] = default if default not in in_use else ""
            if keys[action]:
                kept.append(action)
        self._key = keys

    def keys(self, prefix):
        """The keys of every action whose name starts with `prefix`, in table
        order, for writing hints: keys("root_") -> ["A", "S", ...]."""
        return [self._key[a] for a, _l, _c, _k in ACTIONS
                if a.startswith(prefix) and self._key[a]]
