"""Turn a MIDI file into a demo the app can play (Settings, Help, Play a file).

    python examples/demo_from_midi.py song.mid            # writes song.json
    python examples/demo_from_midi.py song.mid tune.json "My tune"

The app plays a .mid file directly too. What this is for is the list itself:
it is plain JSON, one step a line, so captions can be written into it
(["say", "..."]), parts cut out, and the result kept with the project.

What comes out is all notes: each note of the file at its time, strength
and length, played on whichever string is free. It plays the piece. It does
not say how to play it with six strings and the chord keys; that would need
the notes turned into sweeps, clicks and keys, which nothing does yet.

Needs the `mido` package (pip install mido), as MIDI in does.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from synthet import demo  # noqa: E402


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 2
    source = argv[1]
    target = argv[2] if len(argv) > 2 else os.path.splitext(source)[0] + ".json"
    name = argv[3] if len(argv) > 3 else None
    try:
        made = demo.from_midi(source, name)
    except demo.DemoError as exc:
        print(f"Could not make a demo: {exc}", file=sys.stderr)
        return 1
    with open(target, "w", encoding="utf-8") as f:
        f.write('{"name": ' + json.dumps(made["name"]) + ', "steps": [\n')
        f.write(",\n".join("  " + json.dumps(step) for step in made["steps"]))
        f.write("\n]}\n")
    notes = sum(step[0] == "note" for step in made["steps"])
    seconds = demo.DemoPlayer(made, None).seconds
    print(f"{target}: {notes} notes, {seconds:.0f} seconds")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
