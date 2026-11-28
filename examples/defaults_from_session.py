#!/usr/bin/env python3
"""Turn a saved session into built-in defaults for the synths.

Each synth has its own envelopes: curves, resting values and loop length.
What a synth starts with is three attributes on its class:

    DEFAULTS        lane -> resting value (0..1)
    DEFAULT_CURVES  lane -> [(seconds, value), ...]   (only lanes with a curve)
    DEFAULT_LOOP    the loop's length in seconds      (only if not 8)

To design them by ear: set each synth up in the app the way it should come,
use Save, then run

    python examples/defaults_from_session.py my-session.json

and paste what it prints into the class named above each block
(src/synthet/modulokoto.py, bitstring.py, synth.py).
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

CLASSES = {"modulokoto": "ModuloKotoSynth  (src/synthet/modulokoto.py)",
           "bitstring": "BitStringSynth  (src/synthet/bitstring.py)",
           "strings": "StringSynth  (src/synthet/synth.py)"}


def render(session):
    """The text to paste, for every synth the session has lanes for."""
    out = []
    lanes_by_synth = session.get("lanes_by_synth")
    if not isinstance(lanes_by_synth, dict):
        raise SystemExit("This session has no per-synth lanes: save it again "
                         "with a current version of synthet-adc.")
    for synth, where in CLASSES.items():
        state = lanes_by_synth.get(synth)
        if not state:
            out.append(f"# {where}: not in this session (it was never played), unchanged\n")
            continue
        lanes = state["lanes"]
        rests = ", ".join(f'"{name}": {lane["default"]:.2f}' for name, lane in lanes.items())
        out.append(f"# {where}")
        out.append(f"    DEFAULTS = {{{rests}}}")
        curves = {name: lane["points"] for name, lane in lanes.items() if lane["points"]}
        if curves:
            out.append("    DEFAULT_CURVES = {")
            for name, points in curves.items():
                pts = ", ".join(f"({t:.2f}, {v:.2f})" for t, v in points)
                out.append(f'        "{name}": [{pts}],')
            out.append("    }")
        if abs(float(state["seconds"]) - 8.0) > 1e-9:
            out.append(f"    DEFAULT_LOOP = {float(state['seconds']):g}")
        out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        print(render(json.load(f)))
