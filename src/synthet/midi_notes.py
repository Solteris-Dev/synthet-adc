# midi_notes.py
"""MIDI notes play the strings.

A MIDI keyboard has more keys than the instrument has strings, so each note
that comes in is given a string: the string sounds that note, at the key's
strength, until the key is let go. Six notes can sound at once. The strings'
own notes (the tuning, a chord) are not changed: a string plucked afterwards
from the mouse or the computer keyboard is back on its own note.

This is the logic only, with no MIDI library and no window in it: `handle`
takes any object shaped like a mido message (`type`, and `note`, `velocity`,
`control`, `value` or `pitch` as the type has them), and the engine is asked
for three things: play_note, release_string and set_bend. The window calls it
on its own thread (see app.Main._on_midi).
"""

# A key struck this hard or harder counts as forceful: on the Modulo Koto it
# can burst and start a snarl, as a hard strum from the mouse does. Below it
# a note is clean, however many strings are ringing, so ordinary playing
# (velocities around 60 to 100) never snarls by accident. 112 is fortissimo
# on most keyboards. To be set by ear.
FORCE_FROM = 112
# Letting a key go damps its string, as on a piano; the sustain pedal
# (controller 64) holds strings whose keys have been let go. With False a
# string rings on after its key, as a plucked string does, and the pedal has
# nothing to do.
RELEASE_DAMPS = True
# How far the pitch wheel bends at either end, in semitones.
BEND_RANGE = 2.0
# Notes outside this range are brought into it by octaves (C1 to C7).
LOWEST, HIGHEST = 24, 96

SUSTAIN_PEDAL = 64
ALL_SOUND_OFF, ALL_NOTES_OFF = 120, 123


def in_range(note):
    """`note` moved by octaves into LOWEST..HIGHEST."""
    note = int(note)
    while note < LOWEST:
        note += 12
    while note > HIGHEST:
        note -= 12
    return note


class MidiNotes:
    def __init__(self, engine, n_strings=6, on_note=None):
        """`on_note(string, strength, note)`, if given, is called for each
        note played, so the window can show it."""
        self.engine = engine
        self.n = int(n_strings)
        self.on_note = on_note
        self._string_of = {}                 # note -> its string, while the key is down
        self._holds = {}                     # note -> who has it down, the earliest first
        self._live_keys = {}                 # (channel, raw pitch) -> presses awaiting note-off
        self._keys = 0                       # for naming keys that come with no name
        self._note_on = [None] * self.n      # string -> the note it was last given
        self._order = list(range(self.n))    # strings, the longest unused first
        self._pedal = False
        self._pedalled = set()               # strings held by the pedal, key up

    # -- what comes in ------------------------------------------------------
    def handle(self, msg):
        """Act on one MIDI message. True if it was one this cares about."""
        kind = getattr(msg, "type", None)
        if kind in ("note_on", "note_off"):
            self._live_note(msg)
        elif kind == "control_change" and msg.control == SUSTAIN_PEDAL:
            self._set_pedal(msg.value >= 64)
        elif kind == "control_change" and msg.control in (ALL_SOUND_OFF, ALL_NOTES_OFF):
            self.release_all()
        elif kind == "pitchwheel":
            self.engine.set_bend(BEND_RANGE * max(-1.0, min(1.0, msg.pitch / 8192.0)))
        else:
            return False
        return True

    def _live_note(self, msg):
        # Match releases to the original press even if a file or another
        # key has taken the string since. Folding applies to the voice only.
        key = (getattr(msg, "channel", 0), msg.note)
        if msg.type == "note_on" and msg.velocity > 0:
            self._keys += 1
            who = ("key", self._keys)
            self._live_keys.setdefault(key, []).append(who)
            self.down(msg.note, msg.velocity, who)
        elif key in self._live_keys:
            presses = self._live_keys[key]
            who = presses.pop(0)
            if not presses:
                del self._live_keys[key]
            self.up(msg.note, who)

    def held(self):
        """The notes whose keys are down, lowest first."""
        return sorted(self._string_of)

    def release_all(self):
        """Let go of every string a key or the pedal is holding, and of the
        pedal. For when the notes stop being ours to hold: the keyboard is
        switched to something else, or it says "all notes off"."""
        for string in sorted(set(self._string_of.values()) | self._pedalled):
            self.engine.release_string(string)
        self._string_of.clear()
        self._holds.clear()
        self._live_keys.clear()
        self._pedalled.clear()
        self._pedal = False

    def taken(self, string=None):
        """`string` (every string, with None) has been plucked by something
        else, so whatever it sounds now is not this one's note: any hold on
        it is forgotten, and nothing is let go. Letting a key go later, or
        release_all, then leaves that string to whoever plucked it."""
        strings = set(range(self.n)) if string is None else {int(string)}
        for note, held in list(self._string_of.items()):
            if held in strings:
                del self._string_of[note]
                self._holds.pop(note, None)
        self._pedalled -= strings

    # -- keys ---------------------------------------------------------------
    def down(self, note, velocity, who=None):
        """A note starts. `who` names this one note among others of its
        pitch, for `up` to end exactly this one (a file's notes are
        numbered: two of one pitch may overlap, and end in either order).
        Without it, notes of one pitch end in the order they began."""
        note = in_range(note)
        if who is None:
            self._keys += 1
            who = ("key", self._keys)
        string = self._string_of.get(note)
        if string is None:
            string = self._string_for(note)
            self._holds.pop(note, None)
        self._string_of[note] = string
        # Two can be down on one note (a file with the same note in two
        # parts): the string is that note's until the last of them is up.
        self._holds.setdefault(note, []).append(who)
        self._note_on[string] = note
        self._pedalled.discard(string)
        self._order.remove(string)
        self._order.append(string)
        strength = max(1, min(127, int(velocity))) / 127.0
        self.engine.play_note(string, note, strength, burst=velocity >= FORCE_FROM)
        if self.on_note is not None:
            self.on_note(string, strength, note)

    def _string_for(self, note):
        """The string a new note goes to. The one that last had this note,
        if no key is holding it (so a repeated note is the same string
        plucked again, not two strings on one pitch). Otherwise the string
        unused for longest among those nothing is holding; then among those
        only the pedal is holding; and with a key on every string, the one
        whose key went down first, which loses its note."""
        down = set(self._string_of.values())
        for string in range(self.n):
            if self._note_on[string] == note and string not in down:
                return string
        for held_back in (down | self._pedalled, down):
            for string in self._order:
                if string not in held_back:
                    return string
        stolen = self._order[0]
        for other, string in list(self._string_of.items()):
            if string == stolen:
                del self._string_of[other]
                self._holds.pop(other, None)
        return stolen

    def up(self, note, who=None):
        """A note ends: the one `who` names, or with no name the earliest
        still down on that pitch. A note whose string has gone to something
        else since (another note, the player's pluck) ends nothing."""
        note = in_range(note)
        holds = self._holds.get(note)
        if note not in self._string_of or not holds:
            return                           # its string went to another note
        if who is None:
            holds.pop(0)
        elif who in holds:
            holds.remove(who)
        else:
            return                           # not this note's string any more
        if holds:
            return                           # another is still down on it
        del self._holds[note]
        string = self._string_of.pop(note)
        if self._pedal:
            self._pedalled.add(string)
        elif RELEASE_DAMPS:
            self.engine.release_string(string)

    def _set_pedal(self, down):
        if self._pedal and not down:
            for string in sorted(self._pedalled):
                if RELEASE_DAMPS:
                    self.engine.release_string(string)
            self._pedalled.clear()
        self._pedal = bool(down)
