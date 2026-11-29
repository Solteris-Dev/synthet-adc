# firststeps.py
"""The first steps: a newcomer is walked through making a sound.

The first time the app opens, the strings panel says one thing to do at a
time, and moves on when it has been done: sweep across the strings, click
one, press a number key, press a chord key and strum, stop the strings. It
can be skipped, and once finished or skipped it does not come back unless
asked for (Settings, Help).

This is the logic only, with no window in it. The strings panel shows
whatever is in its `guide` (see PerformanceSurface): a caption, a count, a
pointer drawn where the hand should go, and strings to light up. FirstSteps
is one such guide, moved on by what the player does; a demo that plays by
itself would be another, moved on by a clock.

What the player does reaches it from the router, one call each (see
InputRouter.on_played): "sweep", "click", "key" or "all" for a pluck and how
it was made, "chord" and "open" for the chord keys, "choke".
"""

# How many plucks finish the first step, and the one after a chord key.
SWEEP_PLUCKS = 4
CHORD_PLUCKS = 3
# The last step stays this long, in seconds, then the steps are over.
LAST_STEP_SECONDS = 9.0
# The drawn pointer crosses the strings and comes back in this many seconds.
SWEEP_SECONDS = 2.6
# The ring that says "click here" closes in once in this many seconds.
CLICK_SECONDS = 1.2
# Which string the click step points at (the third from the top).
CLICK_STRING = 2

STEPS = ("sweep", "click", "key", "chord", "choke", "last")
PLUCKS = ("sweep", "click", "key", "all")


class FirstSteps:
    # What its button on the panel says, and that it is a quiet one (a
    # demo's is drawn to be seen: it is the only thing that ends a demo).
    stop_word = "Skip"
    stop_loud = False

    def __init__(self, n_strings=6, on_done=None, on_seen=None):
        """`on_seen()` is called once, when the player has done the last
        thing asked of them or has skipped: from then on the steps count as
        seen, even if the app is closed while the goodbye is still up.
        `on_done(skipped)` is called once, when the goodbye is over or the
        steps are skipped: there is nothing more to show."""
        self.n = int(n_strings)
        self.on_done = on_done
        self.on_seen = on_seen
        self._seen = False
        self.index = 0
        self.done = False
        self._plucks = 0             # plucks counted towards the step in hand
        self._chord = False          # a chord key has been pressed (chord step)
        self._since = None           # when the step in hand began, once known
        self._now = 0.0

    # -- where it is ----------------------------------------------------------
    @property
    def step(self):
        return STEPS[self.index]

    def title(self):
        return f"First steps \u00b7 {self.count()}"

    def keys_down(self):
        return []

    def count(self):
        """"2 of 5": the last step is a goodbye and is not counted."""
        total = len(STEPS) - 1
        return f"{min(self.index + 1, total)} of {total}"

    def caption(self, keys, hover=True, strumming=True, muted=False):
        """What to do now, in one line. `keys(prefix)` gives the keys bound
        to the controls whose names start with `prefix`, as they are now.
        `hover` is whether the mouse strums without a button held;
        `strumming` whether the mouse strums at all (it does not in the
        other two modes); `muted` whether the app is muted."""
        if muted:
            return (f"The sound is muted. Press {keys('choke')} or Esc to hear the "
                    "strings again.")
        if not strumming:
            return "The first steps are for the MOUSE_STRUM mode: pick it in the Mode list."
        step = self.step
        if step == "sweep":
            if hover:
                return "Move the mouse up and down across the strings."
            return "Hold the left button and drag up and down across the strings."
        if step == "click":
            return "Now click on one string."
        if step == "key":
            return f"Press a number key: {keys('pick_')} each pluck one string."
        if step == "chord":
            if not self._chord:
                return f"Press a chord key: {keys('root_')}. It makes no sound by itself."
            return "Now strum again: the strings play that chord."
        if step == "choke":
            return f"Press {keys('choke')} to stop the strings."
        return "That is all it takes. The gear button has Help and a demo; F1 lists every control."

    # -- what the panel draws -------------------------------------------------
    def pointer(self):
        """Where the drawn pointer is: None, or (kind, string), with
        `string` a place among the strings as a number (0 the top string,
        n - 1 the bottom one, in between for between). "move" is a hand
        moving; "press" a place to click, with how far its ring has closed
        (0 to 1) as a third item."""
        elapsed = self._elapsed()
        if self.step == "sweep" or (self.step == "chord" and self._chord):
            phase = (elapsed % SWEEP_SECONDS) / SWEEP_SECONDS
            there = 1.0 - abs(1.0 - 2.0 * phase)             # 0 to 1 and back
            return ("move", -0.4 + there * (self.n - 0.2))
        if self.step == "click":
            return ("press", float(CLICK_STRING), (elapsed % CLICK_SECONDS) / CLICK_SECONDS)
        return None

    def lit(self):
        """Strings to light up, as {string: how much, 0 to 1}."""
        if self.step == "click":
            closing = (self._elapsed() % CLICK_SECONDS) / CLICK_SECONDS
            return {CLICK_STRING: 0.25 + 0.35 * closing}
        return {}

    # -- what moves it on -----------------------------------------------------
    def tick(self, now):
        """The time, in seconds, from any clock that only goes forward."""
        self._now = float(now)
        if self._since is None:
            self._since = self._now
        if not self.done and self.step == "last" and self._elapsed() >= LAST_STEP_SECONDS:
            self._finish(skipped=False)

    def note(self, kind, string=None):
        """Something was played (see the module's text for the kinds)."""
        if self.done:
            return
        step = self.step
        if step == "sweep" and kind == "sweep":
            self._plucks += 1
            if self._plucks >= SWEEP_PLUCKS:
                self._next()
        elif step == "click" and kind == "click":
            self._next()
        elif step == "key" and kind in ("key", "all"):
            self._next()
        elif step == "chord":
            if kind == "chord":
                self._chord = True
                self._since = self._now
            elif self._chord and kind in PLUCKS:
                self._plucks += 1
                if self._plucks >= CHORD_PLUCKS:
                    self._next()
        elif step == "choke" and kind == "choke":
            self._next()

    def skip(self):
        if not self.done:
            self._finish(skipped=True)

    # -- inside ----------------------------------------------------------------
    def _elapsed(self):
        return 0.0 if self._since is None else max(0.0, self._now - self._since)

    def _next(self):
        self.index = min(self.index + 1, len(STEPS) - 1)
        self._plucks = 0
        self._chord = False
        self._since = self._now
        if self.step == "last":
            self._mark_seen()

    def _mark_seen(self):
        if not self._seen:
            self._seen = True
            if self.on_seen is not None:
                self.on_seen()

    def _finish(self, skipped):
        self._mark_seen()
        self.done = True
        if self.on_done is not None:
            self.on_done(skipped)
