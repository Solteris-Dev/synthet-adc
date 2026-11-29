# demo.py
"""A demo: the app plays itself, to show what it does.

A demo is a list of steps with a name. The player goes through the list on a
clock, tells a *stage* what to do (the app is the stage: it plucks, clicks
and presses through its own handlers, never by moving the real mouse or
faking real keys), and tells the strings panel what to draw: a caption, a
dot where the hand would be, the keys that are down. It is one of the
panel's guides (see firststeps.py for the other).

The steps, each a list whose first item says what it is:

    ["say", text]                  the caption from here on. {pick_},
                                   {root_}, {choke} and the like are filled
                                   in with the keys bound to those controls.
    ["wait", seconds]              let time pass.
    ["sweep", from, to, seconds, strength]
                                   the hand goes from one place among the
                                   strings to another and plucks each string
                                   it crosses, at `strength` (0 to 1).
                                   Places are numbers: 0 is the top string,
                                   5 the bottom one of six, -0.5 just above
                                   the top one. Takes `seconds`.
    ["click", string]              a click on that string.
    ["key", control, seconds]      the key for `control` (a name from
                                   keymap.py: "root_1", "pick_3", "choke"...)
                                   goes down, and comes up `seconds` later.
    ["synth", name]                switch to that synth.
    ["mode", name]                 switch to that input mode ("MOUSE_STRUM").
    ["note", note, strength, seconds]
                                   a string sounds that MIDI note for that
                                   long, as a MIDI keyboard would play it.

Only "sweep" and "wait" take time. Everything else happens at once and the
list goes straight on: three "note" steps in a row are a chord, and a "say"
is on screen from that moment until the next one, for as long as the sweeps
and waits after it add up to. So "wait" is what gives a caption time to be
read, and what spaces clicks, keys and notes.

Two kinds of thing are in that list, and they are not the same. Sweeps,
clicks and keys are *moves*: what a hand does, and so what someone watching
can do after. A "note" is a *sound*: it says which pitch, not how to finger
it on six strings and eight chord keys. A demo made from a MIDI file (see
from_midi) is all notes: it plays the piece and lights the strings, and it
does not teach how to play it.

What a demo plays is in the list: how hard each sweep is, and when each
thing happens, counted from the demo's start and not from frame to frame.
So it plays the same in a small window as in a large one, on a slow machine
as on a fast one, and when it is made into a video. (What it plays *on* is
the player's: the synth unless the list picks one, the tuning, the chord the
strings were on until the list presses a chord key, any bend, the envelopes
and the volume.)

The player can play along the whole time: their mouse and keys work as
ever while a demo plays, and only its Stop button ends it. So a demo is
also something to play over, a MIDI file most of all.

Beside "name" and "steps" a demo may say what kind of thing it is, in
"what" ("MIDI file"): the panel then shows that in place of "Demo".

This is the logic only, with no window in it.
"""
import json
import os

# How long a click's ring stays, and how long a key stays shown after it has
# come up, in seconds.
CLICK_SECONDS = 0.45
KEY_SHOWN_SECONDS = 0.35
# The dot takes at most this long to get to where its next sweep or click
# starts. (That is for the eye; nothing is plucked on the way.)
GLIDE_SECONDS = 0.25
# Time left at the end of the list before the demo is over.
TAIL_SECONDS = 1.0

# A caption has to stay up long enough to be read: this long whatever it
# says, and this much for each word.
READ_SECONDS = 2.0
READ_SECONDS_A_WORD = 0.32

KINDS = {"say": 1, "wait": 1, "sweep": 4, "click": 1, "key": 2, "synth": 1, "mode": 1,
         "note": 3}


class DemoError(ValueError):
    """A demo that cannot be played, with why in words for the player."""


def check(demo):
    """`demo` as {"name": str, "steps": [...]} with every step checked, or
    DemoError saying what is wrong with it. Anything may be in a file."""
    if not isinstance(demo, dict) or not isinstance(demo.get("steps"), list):
        raise DemoError("this is not a demo: it has no list of steps")
    name = demo.get("name")
    steps = []
    for number, step in enumerate(demo["steps"], 1):
        where = f"step {number}"
        if not isinstance(step, (list, tuple)) or not step \
                or not isinstance(step[0], str) or step[0] not in KINDS:
            raise DemoError(f"{where} is not a step this app knows: {step!r}")
        kind, values = step[0], list(step[1:])
        if len(values) != KINDS[kind]:
            raise DemoError(f"{where} ({kind}) should have {KINDS[kind]} values, not {len(values)}")
        texts = {"say": (0,), "key": (0,), "synth": (0,), "mode": (0,)}.get(kind, ())
        for at, value in enumerate(values):
            if at in texts:
                if not isinstance(value, str) or not value:
                    raise DemoError(f"{where} ({kind}) needs words, not {value!r}")
            elif isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or value != value or abs(value) > 1e6:
                raise DemoError(f"{where} ({kind}) needs a number, not {value!r}")
        if kind in ("wait", "sweep", "key", "note") and values[-1 if kind != "sweep" else 2] < 0:
            raise DemoError(f"{where} ({kind}) cannot take less than no time")
        if kind == "note" and not 0 <= int(values[0]) <= 127:
            raise DemoError(f"{where} is not a MIDI note: {values[0]!r}")
        steps.append([kind] + values)
    checked = {"name": name if isinstance(name, str) and name else "A demo", "steps": steps}
    if isinstance(demo.get("what"), str) and demo["what"]:
        checked["what"] = demo["what"]
    return checked


def is_demo_file(path):
    """Whether the file at `path` is one to play: a MIDI file by its name,
    or JSON holding a list of steps. (A saved session is JSON too, and has
    no such list.) A file that cannot be read is not one."""
    if str(path).lower().endswith((".mid", ".midi")):
        return True
    try:
        with open(path, "r", encoding="utf-8") as f:
            held = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(held, dict) and isinstance(held.get("steps"), list)


def load(path):
    """A demo from a file: a list of steps saved as JSON, or a MIDI file."""
    if str(path).lower().endswith((".mid", ".midi")):
        return from_midi(path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return check(json.load(f))
    except (OSError, ValueError) as exc:
        if isinstance(exc, DemoError):
            raise
        raise DemoError(f"could not read {path}: {exc}") from exc


# What a MIDI file is told at its start, and what it is left saying. The
# first two are always said; each of the others only of a file it is true
# of ({most} is the most notes the file has sounding at once). A caption
# stays up for FILE_SAY_SECONDS, then the next one comes.
FILE_SAY_SECONDS = 6.0
FILE_SAYS = {
    "start": "This file plays on the six strings, with the sound you have chosen.",
    # The first caption of a file that loses something: {what} is the
    # FILE_TAGS of what is true of it, so that even a file too short for
    # the sentences after it has said so.
    "start, changed": "On six strings this file changes: {what}.",
    "crowded": "It has up to {most} different notes at once. Six strings play the newest six.",
    "folded": "Its notes too low or too high for the strings are moved by octaves.",
    "drums": "Its drum part plays as notes: there are no drums here yet.",
    "left out": "Pitch bends are left out. The file uses the sound you chose.",
    "pedal": "The MIDI sustain pedal is left out.",
    "along": "Play along: your mouse and keys work as ever. Stop, on the right, ends it.",
}


FILE_TAGS = {
    "crowded": "chords over six notes",
    "folded": "far octaves",
    "drums": "drums",
    "left out": "bends",
    "pedal": "sustain pedal",
}


def file_says(most=0, folded=False, drums=False, left_out=False, pedal=False):
    """The captions for a MIDI file, in order: what is true of it. `most`
    is the most different notes it has sounding at once, counted as the
    strings will play them (see from_midi)."""
    true = [name for name, is_so in (("crowded", most > 6), ("folded", folded),
                                     ("drums", drums), ("left out", left_out),
                                     ("pedal", pedal)) if is_so]
    if not true:
        return [FILE_SAYS["start"], FILE_SAYS["along"]]
    what = ", ".join(FILE_TAGS[name] for name in true)
    return ([FILE_SAYS["start, changed"].format(what=what)]
            + [FILE_SAYS[name].format(most=most) for name in true] + [FILE_SAYS["along"]])


def from_midi(path, name=None):
    """A demo that plays a MIDI file: every note in it, at its time and
    strength, on whichever string is free (see midi_notes.MidiNotes). All
    its steps are notes, not moves: it plays the piece, it does not teach
    how to play it. Its captions say what the file loses on six strings
    (see file_says). Needs the `mido` package, as MIDI in does."""
    from .midi_notes import in_range
    try:
        import mido
    except Exception as exc:            # not installed, or no backend
        raise DemoError("MIDI files need the mido package, which is not installed "
                        "(pip install mido)") from exc
    try:
        song = mido.MidiFile(str(path))
        messages = list(song)           # in order, with `time` in seconds since the last
    except Exception as exc:
        raise DemoError(f"could not read {path} as a MIDI file: {exc}") from exc
    now, last, down, steps = 0.0, 0.0, {}, []
    notes = []                          # (start, note, strength, seconds)
    drums = bends = pedal = False
    for msg in messages:
        now += float(getattr(msg, "time", 0.0) or 0.0)
        kind = getattr(msg, "type", "")
        key = (getattr(msg, "channel", 0), getattr(msg, "note", None))
        if kind == "pitchwheel":
            bends = True
        elif kind == "control_change" and msg.control == 64:
            pedal = True
        if kind == "note_on" and msg.velocity > 0:
            drums = drums or getattr(msg, "channel", 0) == 9      # the drum channel
            down.setdefault(key, []).append((now, msg.velocity))
        elif kind in ("note_off", "note_on") and down.get(key):
            start, velocity = down[key].pop(0)
            notes.append((start, int(msg.note), velocity / 127.0, max(0.05, now - start)))
    for (channel, note), still in down.items():           # never let go: until the end
        for start, velocity in still:
            notes.append((start, int(note), velocity / 127.0, max(0.05, now - start)))
    if not notes:
        raise DemoError(f"{path} has no notes in it")
    notes.sort()
    end = max(start + seconds for start, _, _, seconds in notes)
    # The most different notes sounding at once, as the strings will play
    # them: moved into range, and one string for a pitch however many parts
    # have it. Ends come before starts where they meet.
    edges = sorted([(start, 1, in_range(note)) for start, note, _, _ in notes]
                   + [(start + seconds, 0, in_range(note)) for start, note, _, seconds in notes],
                   key=lambda edge: (edge[0], edge[1]))
    most, sounding = 0, {}
    for _, starts, pitch in edges:
        sounding[pitch] = sounding.get(pitch, 0) + (1 if starts else -1)
        if sounding[pitch] <= 0:
            del sounding[pitch]
        most = max(most, len(sounding))
    says = file_says(most=most, folded=any(in_range(note) != note for _, note, _, _ in notes),
                     drums=drums, left_out=bends, pedal=pedal)
    # Captions and notes in one list, in time. A caption that would come
    # after the last note has ended is not said.
    timeline = [(at * FILE_SAY_SECONDS, 0, ["say", text]) for at, text in enumerate(says)
                if at == 0 or at * FILE_SAY_SECONDS < end]
    timeline += [(start, 1, ["note", note, round(strength, 3), round(seconds, 4)])
                 for start, note, strength, seconds in notes]
    for at, _, step in sorted(timeline, key=lambda item: (item[0], item[1])):
        if at > last:
            steps.append(["wait", round(at - last, 4)])
            last = at
        steps.append(step)
    steps.append(["wait", round(max(0.0, end - last), 4)])
    title = name or os.path.basename(str(path))
    return check({"name": title, "what": "MIDI file", "steps": steps})


def read_seconds(text):
    """How long a caption has to stay up to be read."""
    return max(READ_SECONDS, READ_SECONDS_A_WORD * len(str(text).split()))


def captions(demo):
    """Each caption of a demo with how long it stays up: [(text, seconds)]."""
    shown, text, since, now = [], None, 0.0, 0.0
    for step in check(demo)["steps"]:
        kind = step[0]
        if kind == "say":
            if text is not None:
                shown.append((text, now - since))
            text, since = step[1], now
        elif kind == "wait":
            now += step[1]
        elif kind == "sweep":
            now += step[3]
    if text is not None:
        shown.append((text, now - since + TAIL_SECONDS))
    return shown


class DemoPlayer:
    # What ends it is its button on the panel, and nothing else: the player
    # is free to play along. So the button is drawn to be seen.
    stop_word = "Stop"
    stop_loud = True

    def __init__(self, demo, stage, n_strings=6, on_done=None):
        """`stage` does what the list says: pluck(string, strength),
        click(string), key_down(control), key_up(control), set_synth(name),
        set_mode(name), note_on(note, strength, which), note_off(note,
        which), where `which` numbers the list's notes, so that the end of
        one is never taken for the end of another of the same pitch. If it has
        a `heard(kind, string)`, it is told what is played on the app while
        the demo runs, the player's doings and its own alike.
        `on_done(stopped)` is called once, when the list has run out or the
        demo is stopped."""
        demo = check(demo)
        self.name = demo["name"]
        self.what = demo.get("what", "Demo")
        self.stage = stage
        self.n = int(n_strings)
        self.on_done = on_done
        self.done = False
        self._start = None
        self._elapsed = 0.0
        self._events = []               # (time, order, kind, values), in order
        self._paths = []                # (t0, t1, from, to): where the dot is
        self._says = []                 # (time, text)
        self._clicks = []               # (time, string)
        self._keys = []                 # (down, up, control)
        self._next = 0
        self._compile(demo["steps"])

    # -- the list, laid out in time ----------------------------------------
    def _compile(self, steps):
        now, order, notes = 0.0, 0, 0

        def at(time, kind, *values):
            nonlocal order
            self._events.append((time, order, kind, values))
            order += 1

        for step in steps:
            kind = step[0]
            if kind == "say":
                self._says.append((now, step[1]))
            elif kind == "wait":
                now += step[1]
            elif kind == "sweep":
                start, end, seconds, strength = step[1:]
                self._paths.append((now, now + seconds, float(start), float(end)))
                lo, hi = min(start, end), max(start, end)
                if end > start:
                    crossed = [s for s in range(self.n) if lo < s <= hi]
                else:
                    crossed = [s for s in reversed(range(self.n)) if lo <= s < hi]
                for string in crossed:
                    part = (string - start) / (end - start) if end != start else 0.0
                    at(now + seconds * part, "pluck", string, float(strength))
                now += seconds
            elif kind == "click":
                string = int(step[1])
                if 0 <= string < self.n:
                    self._paths.append((now, now, float(string), float(string)))
                    self._clicks.append((now, string))
                    at(now, "click", string)
            elif kind == "key":
                at(now, "key_down", step[1])
                at(now + step[2], "key_up", step[1])
                self._keys.append((now, now + step[2], step[1]))
            elif kind == "synth":
                at(now, "set_synth", step[1])
            elif kind == "mode":
                at(now, "set_mode", step[1])
            elif kind == "note":
                note, strength, seconds = int(step[1]), float(step[2]), step[3]
                notes += 1
                at(now, "note_on", note, strength, notes)
                at(now + seconds, "note_off", note, notes)
        self._events.sort(key=lambda event: (event[0], event[1]))
        last = max([event[0] for event in self._events] + [now])
        self.seconds = last + TAIL_SECONDS

    # -- what the panel draws -----------------------------------------------
    def title(self):
        return f"{self.what} · {self.name}"

    def caption(self, keys, hover=True, strumming=True, muted=False):
        """The words on screen now. `keys(prefix)` gives the keys bound to
        the controls whose names start with `prefix`. (The other three are
        for the first steps, which share the panel's way of asking.)"""
        if muted:
            # Mute is the player's, and a demo does not take it off.
            return f"The sound is muted. Press {keys('choke')} or Esc to hear this."
        text = ""
        for time, said in self._says:
            if time <= self._elapsed:
                text = said
        return _filled(text, keys)

    def progress(self):
        """How far along it is: (seconds gone, seconds in all)."""
        return (min(self._elapsed, self.seconds), self.seconds)

    def pointer(self):
        """Where the dot is: None before the hand has been anywhere;
        ("press", place, how far the ring has closed) just after a click;
        else ("move", place)."""
        now = self._elapsed
        for time, string in self._clicks:
            if time <= now < time + CLICK_SECONDS:
                return ("press", float(string), (now - time) / CLICK_SECONDS)
        place, last_end = None, None
        for t0, t1, start, end in self._paths:
            if now >= t1:
                place, last_end = end, t1
            elif now >= t0:
                return ("move", start + (end - start) * (now - t0) / max(1e-9, t1 - t0))
            else:                        # the next one has not begun: on the way to it
                if place is None:
                    return None if t0 - now > GLIDE_SECONDS else ("move", start)
                glide = min(GLIDE_SECONDS, t0 - last_end)
                if now >= t0 - glide and glide > 0:
                    return ("move", place + (start - place) * (now - (t0 - glide)) / glide)
                return ("move", place)
        return None if place is None else ("move", place)

    def lit(self):
        return {}

    def keys_down(self):
        """The controls whose keys are shown as down now."""
        now = self._elapsed
        return [control for down, up, control in self._keys
                if down <= now < up + KEY_SHOWN_SECONDS]

    # -- what moves it on ---------------------------------------------------
    def tick(self, now):
        """The time, in seconds, from any clock that only goes forward."""
        if self.done:
            return
        if self._start is None:
            self._start = float(now)
        self._elapsed = max(self._elapsed, float(now) - self._start)
        while self._next < len(self._events) and self._events[self._next][0] <= self._elapsed:
            _time, _order, kind, values = self._events[self._next]
            self._next += 1
            getattr(self.stage, kind)(*values)
            if self.done:               # the stage stopped it
                return
        if self._elapsed >= self.seconds:
            self._finish(stopped=False)

    def note(self, kind, string=None):
        """Something was played on the app (see InputRouter.on_played)."""
        heard = getattr(self.stage, "heard", None)
        if heard is not None and not self.done:
            heard(kind, string)

    def skip(self):
        """Stop it now (its Stop button)."""
        if not self.done:
            self._finish(stopped=True)

    def _finish(self, stopped):
        self.done = True
        if self.on_done is not None:
            self.on_done(stopped)


class _Keys(dict):
    def __init__(self, keys):
        super().__init__()
        self._keys = keys

    def __missing__(self, prefix):
        return self._keys(prefix)


def _filled(text, keys):
    """`text` with {pick_}, {root_}, {choke}... filled in from the key map.
    A caption with braces that are nothing of the kind is shown as it is."""
    try:
        return text.format_map(_Keys(keys))
    except (KeyError, ValueError, IndexError, AttributeError):
        return text


# The demo the app comes with is in tours.py, a file of nothing but lists:
# that is where its words and its timing are changed.
from .tours import TOUR  # noqa: E402


def tour():
    """The tour the app comes with, as a list of its own to play."""
    return {"name": TOUR["name"], "steps": [list(step) for step in TOUR["steps"]]}
