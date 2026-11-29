# tours.py
"""The demos the app comes with, as plain lists. Nothing else is in here.

To change what a demo says, edit the words after "say". To change how long
something takes, edit the number after "wait" (seconds of nothing), or the
third number of a "sweep" (how long the hand takes to cross). Every kind of
step is set out at the top of demo.py.

In a caption, {pick_}, {root_}, {root_1}, {choke} and the like are filled
in with the keys those controls are on, so the words stay true when the
player has moved a key.

How the tour is put together, for whoever tunes it:

  * It opens on a sound. The first strum is under way half a second in, and
    the caption that names what is happening is already up.
  * One caption for one thing to see: the caption changes when what the
    hand does changes, and not before.
  * It ends on a phrase, four bars of the three chords it has just shown,
    so that the last thing heard is music and not a sentence.
  * It leaves the player room: a few seconds of nothing before the phrase,
    and after it the one bar to try, key by key.

The phrase is in time. BEAT is the length of one beat in seconds and STRUM
how long the hand takes to cross the strings on the first beat of a bar:
change BEAT to play it faster or slower.
"""

BEAT = 0.6
STRUM = 0.22
# How hard the chords are strummed (0 to 1). On the Modulo Koto a strum of
# 0.4 or harder starts a snarl, and the tour snarls once, on purpose, with
# its one hard strum: the chords and the phrase stay under that.
SOFT = 0.37


def _bar(chord):
    """One bar of the phrase: the chord key and a strum on the first beat,
    then three single strings from the number keys, a beat apart."""
    return [
        ["key", chord, 0.3],
        ["sweep", -0.5, 5.5, STRUM, SOFT], ["wait", BEAT - STRUM],
        ["key", "pick_4", 0.15], ["wait", BEAT],
        ["key", "pick_5", 0.15], ["wait", BEAT],
        ["key", "pick_4", 0.15], ["wait", BEAT],
    ]


TOUR = {
    "name": "A short tour",
    "steps": [
        # The tour is about the mode the app opens in, where the mouse
        # strums, and the sound it opens on. Both are put back afterwards.
        ["mode", "MOUSE_STRUM"],
        ["synth", "modulokoto"],

        # -- the mouse ----------------------------------------------------
        ["say", "The app is playing by itself. The dot is the mouse, crossing the strings."],
        ["wait", 0.4],
        ["sweep", -0.5, 5.5, 0.9, 0.35], ["wait", 1.6],
        ["sweep", 5.5, -0.5, 0.9, 0.35], ["wait", 1.8],
        ["say", "Cross them slowly, and it is soft."],
        ["sweep", -0.5, 5.5, 2.2, 0.22], ["wait", 1.2],
        ["say", "Cross them fast, and it is loud. A hard strum makes this sound snarl."],
        ["sweep", 5.5, -0.5, 0.2, 0.95], ["wait", 4.4],
        ["say", "{choke} stops the strings."],
        ["wait", 0.9],
        ["key", "choke", 0.3], ["wait", 1.4],

        # -- one string at a time -----------------------------------------
        ["say", "A click plays one string."],
        ["wait", 0.3],
        ["click", 2], ["wait", 0.6], ["click", 3], ["wait", 0.6], ["click", 1], ["wait", 1.2],
        ["say", "So do the keys {pick_}, one string each."],
        ["wait", 0.3],
        ["key", "pick_4", 0.15], ["wait", 0.3], ["key", "pick_3", 0.15], ["wait", 0.3],
        ["key", "pick_2", 0.15], ["wait", 0.3], ["key", "pick_3", 0.15], ["wait", 0.3],
        ["key", "pick_4", 0.15], ["wait", 1.4],

        # -- chords ---------------------------------------------------------
        # (The first key makes the chords major ones, whatever kind the
        # player had chosen. It is put back afterwards.)
        ["say", "A chord key changes the notes of all six strings. The {root_1} key is one chord."],
        ["wait", 1.8],
        ["key", "quality_maj", 0.0], ["key", "root_1", 0.5], ["wait", 0.5],
        ["sweep", -0.5, 5.5, 0.7, SOFT], ["wait", 2.2],
        ["say", "The {root_4} key is another."],
        ["key", "root_4", 0.5], ["wait", 0.5],
        ["sweep", -0.5, 5.5, 0.7, SOFT], ["wait", 1.5],
        ["say", "And the {root_5} key."],
        ["key", "root_5", 0.5], ["wait", 0.5],
        ["sweep", -0.5, 5.5, 0.7, SOFT], ["wait", 1.7],
        # A space for the player, before the phrase (Codex's tour had one,
        # and it is the better invitation).
        ["say", "Try one: hold a chord key and cross the strings. Here is a space."],
        ["wait", 4.8],

        # -- the phrase -----------------------------------------------------
        ["say", "Put together, that is music. Play along: your mouse and keys work as ever."],
        ["wait", 0.6],
    ]
    + _bar("root_1") + _bar("root_4") + _bar("root_5") + _bar("root_1")
    + [
        ["key", "root_1", 0.3],
        ["sweep", -0.5, 5.5, 0.9, SOFT], ["wait", 3.2],

        # -- over to the player ---------------------------------------------
        # What to try, in so many keys: the bar the phrase was made of.
        ["say", "Your turn: hold {root_1}, cross the strings, then press {pick_4} {pick_5} {pick_4}."],
        ["wait", 6.0],
    ],
}
