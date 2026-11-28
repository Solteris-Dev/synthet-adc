# storage.py
"""JSON session save / load — now actually wired into the app.

A session captures the current input mode, the string tuning, and every drawn
automation lane so a performance patch can be recalled.
"""
import json
import os
import tempfile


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


def apply_session(data, router, engine):
    """Restore a session dict onto the live router + engine."""
    if "mode" in data:
        router.set_mode(data["mode"])
    if "quality" in data:
        router.quality = data["quality"]
    # Each synth has its own lanes. A session from before that has one set,
    # which belongs to the synth it was saved on.
    synth = data["synth"] if data.get("synth") in engine.SYNTHS else engine.synth_name
    lanes = data.get("lanes_by_synth")
    if not isinstance(lanes, dict) and isinstance(data.get("automation"), dict):
        old = data["automation"]
        lanes = {synth: {"seconds": old.get("seconds"), "lanes": old.get("lanes")}}
    if isinstance(lanes, dict):
        engine.load_all_lanes(lanes)
    # Switching (even to the synth already playing) is what makes the loaded
    # lanes the live ones, and the bank's values the lanes' resting values.
    engine.set_synth(synth, keep_current=False)
    if "warble" in data:
        engine.set_warble(bool(data["warble"]))
    if data.get("tuning"):
        engine.set_tuning(data["tuning"])
    # Each lane carries its parameter's resting value. "params" is only what
    # the values happened to be at the moment of saving (part-way along an
    # envelope, if Play was on), so it is used only by a session that has no
    # lanes, and then as the resting values.
    if not isinstance(lanes, dict):
        for name, val in data.get("params", {}).items():
            engine.set_lane_rest(name, val)
    drive = data.get("fx", {}).get("overdrive")
    if isinstance(drive, dict):
        engine.set_drive_params(drive)
    rev = data.get("fx", {}).get("reverb")
    if isinstance(rev, dict):                  # older sessions have no FX block
        rev = dict(rev)
        engine.set_reverb_enabled(bool(rev.pop("on", True)))
        engine.set_reverb_params(rev)
    s = data.get("settings", {})
    if "hover_strum" in s:
        router.hover_strum = bool(s["hover_strum"])
    if "snap" in s:
        router.set_snap(bool(s["snap"]))
    if "pitch_range" in s:
        router.pitch_range = float(s["pitch_range"])
