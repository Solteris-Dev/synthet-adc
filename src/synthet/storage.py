# storage.py
"""JSON session save / load — now actually wired into the app.

A session captures the current input mode, the string tuning, and every drawn
automation lane so a performance patch can be recalled.

A session file is plain JSON, so anything may be in one: an older version's
fields, a hand edit, half a file. `clean_session` is the one place that
decides what is usable, and `apply_session` only ever applies what came out
of it.
"""
import json
import math
import os
import tempfile

from . import overdrive as drive_fx
from . import reverb as reverb_fx
from .envelope import saved_lane
from .input_router import PITCH_RANGE_LIMITS, Mode
from .synth import CHORD_SHAPES


def save_session(path, data):
    """Write a session so that a failure cannot damage a file already there.

    The JSON is produced in full first (so data that cannot be written fails
    before any file is touched), written to a new file beside the destination,
    and only then moved over it in one step. Any error is raised, with the
    old file as it was and nothing half-written left behind."""
    text = json.dumps(data, indent=2)
    folder = os.path.dirname(os.path.abspath(path))
    handle, temp = tempfile.mkstemp(prefix=".synthet-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(temp, path)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def load_session(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def session_dict(router, engine):
    """Snapshot the live app state into a JSON-serialisable dict."""
    return {
        "version": 2,
        "mode": router.mode.name,
        "quality": router.quality,
        "synth": engine.synth_name,
        "warble": engine.warble_on,
        "tuning": list(engine.tuning),           # the open tuning, not a held chord
        "fit_chords": engine.fit_chords,         # how the chord keys meet that tuning
        "params": dict(engine.param_targets),
        "automation": engine.automation.to_dict(),      # the current synth's lanes
        "lanes_by_synth": engine.all_lanes(),            # every synth's own lanes
        "fx": {"overdrive": dict(engine.drive_params),
               "reverb": dict(engine.reverb_params, on=engine.reverb_on)},
        "settings": {
            "hover_strum": router.hover_strum,
            "snap": router.snap,
            "pitch_range": router.pitch_range,
        },
    }


# -- checking a loaded session ------------------------------------------------
def _number(value, lo=None, hi=None):
    """`value` as a float brought into [lo, hi], or None if it is not a number
    that can be used: a string, a list, true/false, NaN, infinity."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:                # an integer too large for a float
        return None
    if not math.isfinite(value):
        return None
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def _numbers(table, names, lo=None, hi=None):
    """The usable numbers in `table` (a dict, or anything else) under `names`."""
    if not isinstance(table, dict):
        return {}
    found = {name: _number(table.get(name), lo, hi) for name in names}
    return {name: value for name, value in found.items() if value is not None}


def _tuning(value):
    """A list of whole MIDI notes, or None. One note out of range makes the
    whole tuning unusable: there is no sensible way to play half of one."""
    if not isinstance(value, (list, tuple)) or not value:
        return None
    notes = [_number(item) for item in value]
    if any(n is None or n != int(n) or not 0 <= n <= 127 for n in notes):
        return None
    return [int(n) for n in notes]


def _lanes_with_a_rest(state):
    """The lanes, in one synth's saved state, that give a usable resting
    value (judged as the engine judges them, with envelope.saved_lane)."""
    lanes = state.get("lanes") if isinstance(state, dict) else None
    if not isinstance(lanes, dict):
        return set()
    given = set()
    for name, lane in lanes.items():
        usable = saved_lane(lane)
        if usable is not None and usable[1] is not None:
            given.add(name)
    return given


def clean_session(data, synths, lanes):
    """Check a loaded session and return only what can be used from it.

    `synths` and `lanes` are the names the engine knows. A part that is
    missing or makes no sense is simply left out, and that part of the app
    then stays as it is; the rest still loads. Raises ValueError only when
    `data` is not a session at all (the file holds a list, a number, ...).

    Nothing is changed here. `apply_session` runs this first, so a file is
    either refused before anything happens or applied without surprises: no
    half-loaded session, and nothing that could make the audio thread stop."""
    if not isinstance(data, dict):
        raise ValueError("this is not a synthet-adc session")
    clean = {}
    mode = data.get("mode")
    if isinstance(mode, str) and mode in Mode.__members__:
        clean["mode"] = mode
    quality = data.get("quality")
    if isinstance(quality, str) and quality in CHORD_SHAPES:
        clean["quality"] = quality
    synth = data.get("synth")
    if isinstance(synth, str) and synth in synths:
        clean["synth"] = synth
    if isinstance(data.get("warble"), bool):
        clean["warble"] = data["warble"]
    tuning = _tuning(data.get("tuning"))
    if tuning is not None:
        clean["tuning"] = tuning
    if isinstance(data.get("fit_chords"), bool):
        clean["fit_chords"] = data["fit_chords"]

    # Each synth's lanes. The engine checks them lane by lane when it takes
    # them (AudioEngine._clean_lanes), so only their outer shape is looked at
    # here. A session from before per-synth lanes has one set, "automation".
    if isinstance(data.get("lanes_by_synth"), dict):
        clean["lanes_by_synth"] = dict(data["lanes_by_synth"])
    elif isinstance(data.get("automation"), dict):
        clean["automation"] = {"seconds": data["automation"].get("seconds"),
                               "lanes": data["automation"].get("lanes")}
    clean["params"] = _numbers(data.get("params"), lanes, 0.0, 1.0)

    fx = data.get("fx") if isinstance(data.get("fx"), dict) else {}
    if isinstance(fx.get("overdrive"), dict):
        clean["overdrive"] = _numbers(fx["overdrive"], drive_fx.PARAMS)
    if isinstance(fx.get("reverb"), dict):
        clean["reverb"] = _numbers(fx["reverb"], reverb_fx.PARAMS)
        on = fx["reverb"].get("on")
        clean["reverb_on"] = on if isinstance(on, bool) else True

    settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    for name in ("hover_strum", "snap"):
        if isinstance(settings.get(name), bool):
            clean[name] = settings[name]
    pitch_range = _number(settings.get("pitch_range"), *PITCH_RANGE_LIMITS)
    if pitch_range is not None:
        clean["pitch_range"] = pitch_range
    return clean


def apply_session(data, router, engine):
    """Restore a loaded session onto the live router and engine. All of it is
    checked first (see clean_session), so this either raises ValueError
    before changing anything or goes through to the end."""
    data = clean_session(data, engine.SYNTHS, engine.automation.lanes)
    if hasattr(router, "forget_chord"):
        router.forget_chord()               # the Ring frets afresh after a load
    if "mode" in data:
        router.set_mode(data["mode"])
    if "quality" in data:
        router.quality = data["quality"]
    # Each synth has its own lanes. A session from before that has one set,
    # which belongs to the synth it was saved on.
    synth = data.get("synth", engine.synth_name)
    lanes = data.get("lanes_by_synth")
    if lanes is None and "automation" in data:
        lanes = {synth: data["automation"]}
    if lanes is not None:
        engine.load_all_lanes(lanes)
    # Switching (even to the synth already playing) is what makes the loaded
    # lanes the live ones, and the bank's values the lanes' resting values.
    engine.set_synth(synth, keep_current=False)
    if "warble" in data:
        engine.set_warble(data["warble"])
    if "fit_chords" in data:
        engine.set_fit_chords(data["fit_chords"])
    if "tuning" in data:
        engine.set_tuning(data["tuning"])
    # A lane carries its parameter's resting value, and that is what counts.
    # "params" is only what the values happened to be at the moment of saving
    # (part-way along an envelope, if Play was on). It fills in, as a resting
    # value, for any lane the session gives no resting value for: an older
    # or hand-written file may have none, or only some.
    given = _lanes_with_a_rest(lanes.get(synth)) if lanes is not None else set()
    for name, value in data["params"].items():
        if name not in given:
            engine.set_lane_rest(name, value)
    if "overdrive" in data:
        engine.set_drive_params(data["overdrive"])
    if "reverb" in data:                       # older sessions have no FX block
        engine.set_reverb_enabled(data["reverb_on"])
        engine.set_reverb_params(data["reverb"])
    if "hover_strum" in data:
        router.hover_strum = data["hover_strum"]
    if "snap" in data:
        router.set_snap(data["snap"])
    if "pitch_range" in data:
        router.pitch_range = data["pitch_range"]
