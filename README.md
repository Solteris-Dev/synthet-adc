# synthet-adc

A **computer-native instrument** — played like a real instrument, but the
strings live in software and your mouse, tablet, and keyboard are the hands. Super WIP right now.  
All feedback/testing is welcome! 

Three pillars:

1. **A switchable articulation matrix** — continuous pointer motion and
   discrete keys trade the roles of *strumming* and *pitch* depending on a mode
   you can flip live (from the UI or from a MIDI device).
   A MIDI keyboard's notes play the strings.
   
   **Input is handled in a specifically opinionated way that's primarily meant for having fun with no special hardware.**
   
3. **Playhead envelopes** — draw multi-lane automation that loops over
   the performance and drives the sound in real time.
   
   **There's settings for the synths in the software, and they can be drawn on screen/played to modulate the instrument's properties over time.**
   
5. **Impossible instruments** — the voice banks are *physical models of objects
   that cannot exist*, designed so that every impossible law produces a sound
   native to digital machines. The flagship is the **Modulo Koto**.
   
   **They make fun sounds that aren't super realistic.**
   

## Provenance and guarantees

synthet-adc's code is **substantially AI-generated** — mostly-to-entirely, by design and
out in the open; we'd rather say so than pretend otherwise. The author mostly worked with Claude models/GPT-5.6/Gemini/Cursor models.
We stand behind it and test
what matters (100 headless tests, bit-exact DSP equivalence checks, a human in the loop),
and we treat AI-written code as first-class — but it is provided **as-is, with no
guarantees** (see [`LICENSE`](LICENSE) and [`SECURITY.md`](SECURITY.md)). Run it at your
own risk, and if something's off, [open an issue](../../issues/new/choose). 

**This isn't a particularly hardened app, which is due to it being local/LLM generated code.**

## Install & run

### Windows: download and run (no Python needed)

Get the files from the
[Releases page](https://github.com/Solteris-Dev/synthet-adc/releases). A build
marked *Pre-release* there is a beta: newer, and less tried. The
[latest release](https://github.com/Solteris-Dev/synthet-adc/releases/latest)
link always goes to the newest build that is not a beta.

- **`synthet-adc-<version>-windows-setup.exe`** — installer. Installs for your
  user only (no administrator prompt), adds a Start Menu entry, and can be
  removed from *Settings → Apps*.
- **`synthet-adc-<version>-windows-portable.zip`** — no install. Unzip it
  anywhere and run `synthet-adc.exe` from the folder.

Both are 64-bit, for Windows 10 and 11. Three things to expect:

- **Windows will warn about an unknown publisher.** The files are not
  code-signed, so SmartScreen shows "Windows protected your PC" the first
  time. Choose *More info → Run anyway* if you trust this repo. The files are
  built by the [`Windows build`](.github/workflows/windows-build.yml) workflow
  from the tagged source.
- **How far the sound is behind your hands depends on your machine.** The
  app plays through Windows' low-latency sound system (WASAPI, in shared
  mode, so other programs keep their sound). On the machine it was measured
  on, that is about 35 ms. If WASAPI cannot be used, the app still plays,
  through Windows' older sound system, about a fifth of a second late
  (187 ms measured), which you will notice when you play. The app tells you
  when that happens: at start-up the status line reads "Sound is delayed by
  about N ms", and the bottom line of the **FX…** panel always shows the
  sound system in use and its delay.
- **The volume starts at full.** The **Vol** slider opens at 100% and the
  app remembers where you leave it. A limiter after everything else keeps
  every peak below full scale whatever the settings; it does not make loud
  playing quieter than that, so set your own volume before a hard strum.

Everything the app does is in the download: the reverb and the overdrive are
built in, and a MIDI keyboard plays the strings when one is connected.
The licences of what is bundled are in the About box.

Recordings made with **Rec** are saved to `Music\synthet-adc`.

### From source (macOS, Windows, Linux)

Works on **macOS, Windows, and Linux**. You need **Python 3.9+** (3.10+
recommended) and `pip`. Everything installs from PyPI wheels — no compiler
needed for the core app.

### 1. Get the code and make a virtual environment

```bash
cd synthet-adc
python -m venv .venv
```

Activate it (this is the only step that differs per platform):

| Platform | Activate |
| --- | --- |
| macOS / Linux (bash/zsh) | `source .venv/bin/activate` |
| Windows (PowerShell) | `.venv\Scripts\Activate.ps1` |
| Windows (cmd.exe) | `.venv\Scripts\activate.bat` |

> On Windows PowerShell, if activation is blocked, run once:
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

### 2. Install and launch — pick one path

**A. Install as a package (recommended)** — also gives you a `synthet-adc` command:

```bash
pip install -e .            # with MIDI: pip install -e ".[midi]"
synthet-adc                 # or:  python -m synthet
```

**B. No install, run from source** — just the dependencies:

```bash
pip install -r requirements.txt
python run.py
```

Both paths are equivalent; use whichever you prefer. The optional `midi`
extra adds MIDI (notes that play the strings, and mode switching); without it
the app runs the same, played and switched from the window. The reverb and the overdrive are built in and
need nothing extra.

### Platform notes

- **macOS** — works out of the box (CoreAudio). Nothing extra to install.
- **Windows** — works out of the box. Nothing extra to install. Sound goes
  through WASAPI where it can, as in the download (see the note on delay
  above).
- **Linux** — the `sounddevice`/`soundfile` wheels need two system libraries,
  and Qt needs a few X/Wayland libs for the window. On Debian/Ubuntu:
  ```bash
  sudo apt install libportaudio2 libsndfile1 libxcb-cursor0 libxkbcommon0 libegl1
  ```
  (Fedora: `sudo dnf install portaudio libsndfile libxcb libxkbcommon`.)
  For the optional `midi` extra, building `python-rtmidi` from source also needs
  `libasound2-dev` (or a prebuilt wheel, when available).

### Try it without a soundcard or screen

```bash
python examples/render_demo.py        # renders a ~30 s audio tour to a WAV
python tests/test_core.py             # 82 headless self-tests (no pytest needed)
python tests/test_gui.py              # 15 more: the whole window, built off-screen
```

`render_demo.py` needs no audio device or GUI — handy for a headless box or a
quick check that the install works. (The tests also run under `pytest` if you
have it: `pip install pytest && python -m pytest tests/`.)

### Troubleshooting

- **The app runs, but I hear nothing** — to play, move the mouse up and down
  across the strings (the horizontal lines in the top panel), click one, or
  press a number key from `1` to `6`. Then look at
  the small meter beside **Vol**: it shows what the app is sending to the
  sound card.
  - *The meter moves:* the sound is leaving the app. The meter, when you
    hover over it, names the output device in use (so do the status line at
    start-up and the bottom line of **FX…**); check that it is the one you listen on, and its volume. Soft
    playing is quiet (a slow sweep on the Bitstring most of all), so also
    check that **Vol** is to the right. If you changed the
    output device while the app was open, start the app again.
  - *The meter stays empty:* nothing is being played. Check that **Mute** is
    off and **Vol** is not at zero.
- **"No sound: no audio output"** — no output device could be opened (common
  on headless/SSH sessions or in a container). The app says so when it starts
  and opens anyway, silent, with Play and Rec switched off; `render_demo.py`
  still works. Connect or enable an output device and start the app again.
- **The sound is late, or crackles** — open **FX…** and read its bottom line.
  It names the sound system in use, the delay that system reports, and how
  many times the sound card ran out of audio this run. On Windows, a system
  other than WASAPI there means the low-latency stream could not be used (the
  status line gave the reason at start-up). There is no setting for this yet:
  if the low-latency stream crackles on your machine, open an issue and a
  switch back to the older stream will be added.
  On macOS and Linux the app uses the system's default stream, and the delay
  has not been measured.
- **Linux: the window doesn't appear / `xcb` plugin error** — install the Qt
  libs listed above (`libxcb-cursor0` is the usual missing one on newer distros).
- **`No module named synthet` when using `python run.py`** — run it from the
  repo root (the folder containing `run.py`), or use path A (`pip install -e .`).

## The Modulo Koto

> *A six-string koto strung with two's-complement integers: friction is
> truncation, the ceiling is wraparound, and silence is a hard gate one
> quantum wide.*

Physical modelling usually simulates a real object. The Modulo Koto keeps the
machinery — a travelling wave on a string, reflecting through a bridge — but
the string's physics are integer arithmetic, and each impossible law is the
direct cause of a chip-native sound:

| Impossible law | What you hear |
| --- | --- |
| Displacement is quantised to 2^B rungs (B = 3–8, the **bits** lane, live) | staircase waves: pulse-flavoured spectra; buzz that grows *relative* to the note as it decays — tails get grittier, not smoother |
| Displacement space is a ring: past +max **wraps** to −max (integer overflow as law) | the **burst**: a forceful pluck (velocity ≥ 2/3) on a string that is still ringing piles on the old wave and wraps into a tangle of polarity flips, for 15 ms just over the threshold up to 75 ms flat out, and then the note is clean; softer plucks are clean; diving the bits lane wrap-folds ringing notes live |
| The only friction is **truncation-toward-zero** at the bridge — a narrow gate touching 1 cell in K per pass (K = the sustain lane, a 2-bit register: 2/4/8/closed) | terraced, digit-dependent decay: two identical notes die slightly differently; longer strings ring longer; at sustain = 1 the gate closes and rounding **freezes the wave into an immortal drone** |
| **The existence threshold**: motion under one quantum does not exist | notes never fade out — they gate off hard, like a chip channel |
| Space is gridded and the world clock is slow: pitch = sr/(H·(L+0.5)), integer L; the pickup holds values between ticks (ZOH) | the exact NES period-register pitch grid (machine temperament up high); bends **zipper** in integer steps; alias shimmer on high notes |
| One **multiplexed pickup** wire for six strings: a forceful pluck (velocity ≥ 0.4, about all six strings crossed in a tenth of a second) makes the ringing strings take turns on it, 32 samples each | the **snarl**: the chord thins into a harsh hardware arpeggio, for 0.3 s just over the threshold up to 1.75 s flat out, then opens back into the chord. 1.75 s is the limit of one snarl, however hard the playing goes on. If you are still playing when it gets there, it holds on for your next pluck (half a second at most) and opens out on that, so the opening falls on a note; the forceful pluck after that starts a new one. Soft playing, keys and clicks never start it. The **snarl key** (`` ` ``) does, in every mode, for as long as it is held. With **Shift** held, or **Caps Lock** on, only the snarl key snarls |
| **The lattice remembers**: cells beyond the current length are never erased | re-fretting longer pulls ghosts of old notes back into the loop |
| **Quantum evaporation** (the choke gesture): strip one quantum per block | a terraced NES-style release staircase ending in the gate |

Also aboard: **warble** (C64-style arpeggio flicker of the string lengths at
~16 Hz, following the current chord quality — toggle in the control bar) and an
LFSR **noise pick** (`synth.pick_material = "noise"` — the NES noise channel as
pick material).

The design came out of a judged panel of independent "impossible instrument"
proposals; the Koto (digital-artifact-physics lens) won, and the best ideas
from the losers were grafted in. The **bitstring** bank (the runner-up: a
quantised waveguide with error-feedback "rounding debts", smooth continuous
pitch, and resample-preserving re-fretting) ships alongside it — its glassy
theremin-like bends complement the Koto's zipper grid in `MOUSE_PITCH` mode —
plus **strings**, a clean plucked-string bank, as the control group (and the
one bank the overdrive runs on). The app opens on the Koto, and the **Synth**
buttons switch between the three. Each bank keeps **its own envelopes** —
curves, resting values and loop length — with built-in defaults, so switching
synths switches to that synth's set. Bitstring in particular caps its `bits`
lane to a low **1–5 bit** range (the Koto's is 3–8) so the whole lane travel — and the
editor's readout — lands in the crunchy zone where it sounds best; a hard strum
on low bits is a highlight. It also comes with a drawn `bits` envelope over a
1.5 s loop: press **Play** to hear it.

## The window

The top bar has the app's name and where its sound is going, then recording,
Mute and volume, the mode, the synths, and Settings, Save and Load. The modes
are named for what the mouse does: **Mouse strums**, **Mouse bends pitch**,
**Tablet pitch (experimental)**; a saved session still holds the names in
capitals used below (`MOUSE_STRUM`, `MOUSE_PITCH`, `DUAL_ANALOG`). Above the
strings the panel says the one thing to do to make a sound, and at the right
the chord that is held. Each string has the note it will play at its right
end. Under the strings are the keys that matter most, as many as there is room
for; **F1** lists every control. The window can be made as small as
498 × 376 and still be played.

## First steps

The first time the app runs on a machine, the strings panel walks you through
making a sound, one thing at a time, and moves on when you have done it:
sweep the mouse across the strings, click one, press a number key (each
string shows its own), press a chord key and strum, stop the strings. A dot
shows where the hand goes. A sound made some other way first is said to be
one, and after a few seconds with nothing heard the caption says where to put
the pointer. The goodbye has a **Play the demo** button. **Skip** (at the
right of the caption) ends it, and once finished or skipped it does not come
back by itself; **Settings → Help → Show the first steps again** brings it
back. If the sound is muted on the way, the caption says so and how to undo
it. Every sentence is a plain value in `src/synthet/firststeps.py` (`WORDS`).

## The demo

**Settings → Help → Play the demo** makes the app play by itself for about a
minute: it sweeps, clicks, presses number keys and chord keys, and says what
it is doing in a caption. It opens on a strum, snarls once on purpose, leaves
you a few seconds to try a chord, and ends on four bars of the three chords
it has shown. A dot shows where the hand would be, the keys it presses show
as key caps, and the time gone and a line under the caption show how far
along it is. It never moves the real mouse or types real keys: it goes
through the app's own handlers. It plays on the Modulo Koto, in the mode
where the mouse strums, and puts both back afterwards.

**You can play along**: your mouse, keys and choices work as ever while it
plays, and only its red **Stop** button, at the right of the caption, ends
it. What is yours stays yours. The mode, synth or chord you choose while it
plays is what the app is left on, even if the demo changes the same thing
again after you. Stop lets go of the strings the demo plucked and leaves the
ones you are playing. Mute is not taken off: started while muted, a demo
plays unheard and says so. The envelope edits you could undo before the demo
can be undone after it.

The tour is a plain list in `src/synthet/tours.py`: change the words after
`"say"` and the seconds after `"wait"` there. `examples/demos/` has it as a
file, beside a second, shorter tour written separately
(`tour-codex.json`); **Load…** plays either.

**Load…**, in the top bar, plays a **MIDI file** (`.mid`) on the strings, as
well as loading a session; a demo saved as a list of steps (`.json`) plays
from there too. A MIDI file is played note for note on whichever strings are free,
six at a time, on the synth and with the envelopes you have set: you hear the
piece and see the strings light, and can play over it. Its first caption says
what the file loses on six strings, if anything: chords of more than six
notes, notes moved by octaves into the strings' range, a drum part (played as
notes), pitch bends and the sustain pedal (left out). While it plays, the
strings' right ends name the notes that are sounding, and the top bar says
which file. It does not show how to play the piece with the chord keys.
`examples/demo_from_midi.py song.mid` writes the list out as JSON, to add
captions to or cut down. The steps a list may hold are at the top of
`src/synthet/demo.py`. MIDI files need the `midi` extra (the download has it).

`examples/render_demo_video.py out.mp4` makes a **video** of the demo (or of a
file, given after it) with its sound. Nothing is captured from the screen: the
window is built but not shown, the demo is carried out on a clock the script
turns, and each frame is the window's own drawing. So after a change to the
app or to a demo's list, running it again brings the video back in step. It
needs `ffmpeg`.

## Ask 1 — the input matrix

Two articulation **roles**, mapped onto **devices** by the current `Mode`:

| Mode | Mouse / tablet (analog) | Keyboard (discrete) |
| ---- | ----------------------- | ------------------- |
| `MOUSE_STRUM` | **strum** — sweep the cursor across the strings (bare hover strums); a string plucks as the cursor crosses its line; speed = velocity, direction = up/down-stroke; a **click** on a string, with either button, plucks it at a set strength | **pitch** — `a s d f g h j k` chord roots; `q w e r t y` quality; `l` open strings; `1–6` pluck |
| `MOUSE_PITCH` | **pitch** — drag left↔right to bend (koto: zipper steps; bitstring: smooth glide); **right-click resets** to 0 | **strum** — `1–6` pluck |
| `DUAL_ANALOG` (experimental) | **tablet = pitch**, **mouse = strum** | the keys for every mode (below) |

Three keys do the same in every mode. **`Space` chokes** the strings: it damps
whatever is ringing (on the koto, the evaporation staircase). Held down for a
little over half a second, it mutes, as `Esc` does at once. **`7` strums all**
the strings at once. The **snarl key**, `` ` ``, makes the Modulo Koto snarl
for as long as it is held.

A chord type key (`q w e r t y`) acts at once, like a chord key: the chord
that is fretted becomes that type, and the next chords keep it.

**A chord is a shape, held on the tuning.** A chord key does not replace
the strings with a fixed set of notes. It holds each string at the fret a
guitarist holds it at for that chord in standard tuning (E major is
0 2 2 1 0 0, G major 3 2 0 0 0 3, in frets from the lowest string), whatever
the strings are tuned to. In standard tuning that is the chord as guitarists
play it. In a custom tuning the fingering stays and the notes follow the
strings: E7 on Drop D is D B D G♯ B E, the low string a tone lower than
usual. The shapes are standard tuning's, so the further a tuning is from it,
the less a chord key gives the chord it is named for: on Open G the G major
key gives F A D G B F. The lowest string is held where the shape puts it, so
it is not always the root. The chord keys run up the C major scale (`a` is
C, `s` D, `d` E...) whatever the tuning. **`l`** lets go of the chord: the
open strings again.

For a tuning like that there is a second way, chosen in the *Tuning…* window
under **Chord keys play**: *the chord they are named for*. Each string then
goes to the nearest note of the named chord at or above its open note, so
every chord key gives its chord on any tuning, and the tuning changes how a
chord is voiced, not which chord it is (Half-step down no longer lowers the
chords). In standard tuning the two ways are the same. Choosing a preset sets
it to what suits that tuning: the named chords for the open tunings (Open G,
Open D, DADGAD), where players do not use the standard shapes, and the finger
placements for the others. It can be changed afterwards, and setting the
strings one by one leaves it alone.

A chord key plucks nothing, and strings that are ringing **ring out**: each
keeps the note it has and takes its new one when it is next plucked. Hold
**Alt** with the chord key and the ringing strings bend into the new chord at
once instead (on the koto in zipper steps), as every chord change used to.

While the koto snarls, whatever started it, the strings panel warms to a dark
red and the ringing strings take turns being lit, the others dimmed: the
turn-taking on the pickup wire, slowed from 1500 turns a second to 12 so that
it can be seen. The panel behind them pulses gently between two close, dark
reds, three changes a second; *Stronger snarl flicker* in Settings widens the
gap. Both settings stay well inside the usual limits for flashing light.

**Shift** puts the snarl entirely in your hands: while it is held, no strum
starts a snarl, however hard, and one that is running opens out; only the
snarl key snarls (it types `~` then, and still works, as do the other playing
keys). **Caps Lock** does the same, latched: while it is on, only the snarl
key snarls, on the Ring as well (where Shift does something else), and its
light says which way it is set. The strings panel turns violet and the
strings amber while either is, so you can see it on screen too.

The keys in the table are the defaults. **F1** (or ⚙ → *Controls*) lists every
control and lets you give the keyboard ones other keys. A pluck from a key is
always the clean note at full strength: a key press carries no force.

When the window fills the screen, a strip at each side of the strings is kept
free of them, so the cursor can travel from one string to a distant one without
strumming those between.

**Ring** (beside the Mode list, an experiment) lays the strings out as the
circle of fifths while the mouse strums: twelve sides, one per key, C at the
top and G, D, A going clockwise. Each side holds all six strings, running along
it. Reach across a side, outwards or inwards, to strum it: the strings are
fretted to that side's chord first, as a chord key would. The middle has no
strings, so moving round through it changes chord without a sound. Chords next
to each other go together (in C: F and G). With **Shift** held each side plays
its relative minor (C's is Am; for the snarl by hand, use Caps Lock), and
the chord-type keys change what the majors are (`E`: dominant sevenths). While
the first steps or a demo are up, the straight strings are shown.

`MOUSE_PITCH` paints a **semitone grid** with two markers, so you can see where
a bend lands: a solid line and a number for the bend that is sounding, and a
thin dashed line where the cursor is. The **Snap** toggle quantises to in-tune
semitones (off = continuous / microtonal).

**A MIDI keyboard plays the strings.** Each note plucks a string at that
pitch, at the key's strength, and six notes can sound at once; a seventh
takes the string whose key went down first. Letting a key go damps its
string (each synth in its own way: the Koto's evaporates), the sustain pedal
holds, and the pitch wheel bends two semitones either way. Notes below C1 or
above C7 are brought in by octaves. Only a very hard key (velocity 112 and
up) counts as forceful on the Modulo Koto, where it can burst and start a
snarl; ordinary playing is clean. The strings' own notes are not touched: a
string plucked from the mouse or the computer keyboard afterwards is back on
its tuning or chord. MIDI goes in only; the app sends none.

The mode switch is itself an input: CC 80 steps through the modes — plug in
a footswitch and flip roles hands-free. With **Notes play the strings**
switched off in Settings, a `note_on` selects a mode by its note number
instead, which is all MIDI did at first. The choice is remembered per machine.

**Emergency kill switch:** the **Mute** button (or **`Esc`**) instantly silences
the output and chokes every ringing string — hammer it while trying settings so
a drone can't blast your ears. Holding **`Space`** gets there too, and while
muted a press of **`Space`** unmutes.

**Volume:** the **Vol** slider sets the output level after everything else, so
nothing plays louder than it allows, and a limiter keeps the output below full
scale. It opens at 100%, and the app remembers where you leave it.

**Settings** (the ⚙ button) is in tabs, and everything in it applies live.
**Playing**: strum-on-hover or click-drag, the pitch bend range, what a MIDI
keyboard's notes do. **On screen**: which lines of text are shown on the
panels (mode and pitch readout, how-to-play line, envelope help line), and
whether the snarl's flicker is the stronger one. **Help**: the first steps
again, the demo, the list of every control, *Report a problem* (it opens the project's
issues page; *Copy details* puts one line about your copy of the app and its
sound on the clipboard to paste there), and the About box. The strum and bend
preferences are saved with the session, as are the tuning and what the chord
keys play on it; the volume, the key choices, the on-screen text, the MIDI
choice and whether the first steps have been seen are remembered per machine.

**Tuning** (the *Tuning…* button): set each open string's pitch independently of
chord fretting, with common presets (Standard, Drop D, Open G/D, DADGAD,
half-step down). This is a persistent **open tuning** — chord shapes are held
on it, or the named chords fitted to it, as chosen under *Chord keys play*
(see above), and the `l` key or *Drop chord → tuning* goes back to it.
Because it's independent of the chord keys, **every mode plays a properly tuned
instrument** — including `MOUSE_PITCH` and `DUAL_ANALOG`, which otherwise have no
per-string pitch control (only a global bend).

## Ask 2 — playhead envelopes

The lower panel edits seven automation lanes — `gain`, `brightness`, `reverb`,
`drive`, `bits`, `sustain`, `snarl` — and the bar above it has a button for each
lane the current synth uses (`drive` belongs to the strings, `bits` to the Koto
and the Bitstring, `snarl` to the Koto).

| In the editor | Does |
| --- | --- |
| Left-drag | **paints** the selected lane (the stroke overwrites the span it sweeps, so the curve follows the cursor cleanly) |
| Right-click | resets the lane to the synth's default |
| Right-drag | moves the whole lane up or down; on a lane with nothing drawn, that sets its resting value |
| Mouse wheel | makes the loop longer or shorter (hold Ctrl for fine steps) |
| Ctrl+Z · Ctrl+Shift+Z or Ctrl+Y | undo · redo |

**Play** loops the playhead over the lanes; on the Koto, drawing the `bits` lane
is live wrap-folding and the `sustain` lane opens and closes the friction gate.
The `snarl` lane sets how long a snarl lasts: in the middle a forceful pluck
snarls for 0.3 s to 1.75 s depending on its force; at the bottom no pluck
snarls at all; at the top it is twice as long, up to 3.5 s. It rests a quarter
of the way up, where a snarl lasts 0.15 s to just under 0.9 s. A
snarl takes its length from the lane at the moment the pluck starts it, so with
Play on the same strum snarls long in one part of the loop and short in another.
The snarl key is not affected.
When Play goes off, every parameter stays where its envelope left it, so you
go on playing with the sound as it was when you stopped (stopped where the
gain envelope is low, that is quiet). A parameter moves again when Play goes
back on or when you set its lane's resting value.

**Rec** captures the output to a timestamped WAV in your Music folder
(`Music/synthet-adc/take-<date>-<time>.wav`). A take never replaces another,
closing the window while recording saves the take first, and if a take cannot
be saved the app offers another place for it and asks before discarding it.

Sessions (mode, synth, warble, tuning, every synth's envelopes, the effects'
settings) save/load as JSON. A loaded file is checked whole before any of it is
applied, and saving replaces the old file only once the new one is complete.

## Effects

**FX…** opens a panel that stays open while you play.

- **Overdrive** — on the strings synth only (the other two alias by design, and
  clipping would add to that). Settings: Drive, Tone, Clean below, Level. How
  hard it is pushed is the `drive` lane.
- **Reverb** — on every synth, with an On switch. Settings: Decay, Size,
  Diffusion, Pre-delay, Damping, Low cut, Early, Level, Width. How much is
  mixed in is the `reverb` lane. The structure follows Geraint Luff's
  [Let's Write A Reverb](https://signalsmith-audio.co.uk/writing/2021/lets-write-a-reverb/);
  the code is our own.

Both are written in NumPy and are part of the app, so there is nothing to
install. Their default settings were chosen by measurement and have not been
tuned by ear yet. The panel's bottom line counts the times the sound card ran
out of audio this run, and names the sound system in use and its delay.

## Known limits

- **MIDI goes in only.** Notes play the strings; nothing is sent out, and
  there is no choice of MIDI port yet (the first one found is used).
- **Sound delay is measured on one Windows machine only.** There is no setting
  yet to choose the sound device, the sound system or the buffer size.
- **Changing or unplugging the sound device while the app is open** has not
  been tested. Start the app again if the sound stops.
- **`DUAL_ANALOG` is experimental.** Its pen side is tested with made-up pen
  events only, and on the one real tablet tried so far the pen did not work.
  The Mode list marks it so.
- **The panels redraw 60 times a second**, also when nothing moves, which
  keeps part of one CPU core busy while the app is open.

## Layout

| File | Role |
| ---- | ---- |
| `src/synthet/app.py` | Qt window; wiring; what MIDI does; save/load; recorded takes |
| `src/synthet/input_router.py` | **Ask 1** — the strum/pitch role matrix |
| `src/synthet/keymap.py` / `controls.py` | every control in one table; the Controls window that lists them and changes the keys |
| `src/synthet/modulokoto.py` | **the Modulo Koto** — integer-arithmetic physics |
| `src/synthet/bitstring.py` | the Bitstring — quantised waveguide, rounding debts |
| `src/synthet/synth.py` | clean plucked strings + music-theory helpers |
| `src/synthet/audio_engine.py` | RT output stream (low-latency where the machine has one), bank switching, effects, recording |
| `src/synthet/reverb.py` / `overdrive.py` / `onepole.py` | the built-in reverb and overdrive; the one-pole filter both run exactly over a block |
| `src/synthet/levels.py` | per-bank trims, the master volume, the soft limiter |
| `src/synthet/firstsound.py` | a newcomer's first moves (slow sweep, click, key), played through the window and measured; the tests and the exe's self-test both use it |
| `src/synthet/envelope.py` | **Ask 2** — multi-lane playhead automation |
| `src/synthet/surfaces.py` | Qt widgets: performance surface, envelope editor, the control bars |
| `src/synthet/fx_panel.py` | the FX panel |
| `src/synthet/settings.py` / `tuning.py` / `about.py` | Settings (in tabs, with Help); the open-tuning editor; the About box |
| `src/synthet/firststeps.py` | the first steps a newcomer is walked through (the logic; the strings panel draws it) |
| `src/synthet/demo.py` | the demo: a list of steps and the player that carries it out; a MIDI file as a demo |
| `src/synthet/tours.py` | the tour the app comes with, as a plain list to edit |
| `src/synthet/appearance.py` | the colours and widget styling the window and its dialogs share |
| `examples/demos/` | two tours as files, to play with Load… |
| `src/synthet/branding.py` | the logo, as the windows' icon |
| `src/synthet/midi_io.py` / `midi_notes.py` / `storage.py` | optional MIDI in; which string a MIDI note plays; JSON sessions, checked when loaded |
| `packaging/windows/` | the Windows download: PyInstaller spec, a launcher with a self-test, the Inno Setup installer |
| `run.py` · `requirements.txt` · `pyproject.toml` | launch from source · deps · package/install config |
| `tests/` | 100 headless tests, incl. **bit-exact** equivalence of both banks' chunk-vectorised loops against naive per-sample references, and the effects' block versions against per-sample ones |
| `examples/render_demo.py` | offline audio tour, no device needed |
| `examples/defaults_from_session.py` | turns a saved session into built-in defaults for the synths |
| `examples/demo_from_midi.py` | turns a MIDI file into a demo, as a list to edit |
| `examples/render_demo_video.py` | makes a video of a demo, with its sound, from the app's own window (needs `ffmpeg`) |

## Engineering notes

* Both impossible banks run the classic block-vectorised waveguide trick
  (gather → vector math → scatter in chunks bounded by the loop length); the
  bound proofs live in the docstrings and the tests pin bit-exactness.
* Real bugs found and fixed en route, in case you're curious what the physics
  cost: a `round()`-quantiser freezes decay at ~1/(2(1−a)) rungs (fixed with
  per-slot error feedback — "each rung remembers what it owes"); pure
  truncation friction bleeds ~0.5 quantum/pass (far too dead — fixed with the
  narrow-gate law); and a fixed-phase gate resonates number-theoretically with
  the loop length, making some notes immortal (fixed by rotating the gate
  phase per block).
* Descends from the `python-instrument-thingie` prototype; its bugs (a local
  `pedalboard.py` shadowing the pip package, unwired MIDI/storage, a broken
  duplex path) are fixed here. The reverb and the overdrive are now the app's
  own NumPy code, and MIDI is an optional extra.
* Two threads share the engine: the window's and the sound card's. Each piece
  of state has one writer. The window writes the envelope lanes; the audio
  thread writes the voice bank, the effects and the parameter targets; the
  rest crosses over as queued commands. A synth switch builds the new bank on
  the window's thread and hands it over on the audio thread.
* If the audio callback ever raises, that block is silent, the fault is counted
  and shown in the status line, and the stream keeps running.
