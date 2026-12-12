# The instrument proof of 2026-12-01, as run

The scripts that played a Zynthian on a Pi 5 as an instrument and measured what came out: notes, bend, sustain,
program change, MPE, MIDI out and load, once under stock jack2 with MIDI 1.0 (leg A), once under PipeWire (leg B), and
with the MIDI 2.0 UMP input of plugin-hostd#363. They are kept as they ran, so a result can be traced to the code that
made it. They are not a test suite: the paths of the run (`/root/ip2-2026-12-01`) are written into them.

The method: a chain is a crafted snapshot restored as Zynthian's `last_state` (`mksnap.py`, `zynload.sh`); the keyboard
is a JACK client whose MIDI port is marked physical (`zynprobe.py`), or a UMP MIDI 2.0 client of the ALSA sequencer
(`ump_play.c`, `umpprobe.py`); the sound is measured at the processor's JACK outputs.

| File | What it does |
|---|---|
| `mksnap.py`, `zynload.sh` | write a one-synth snapshot; restore it as `last_state`, restart Zynthian, take a picture |
| `zynprobe.py` | the MIDI 1.0 keyboard and the recorder: scenarios basic, pc, mpe, load, onset, midiout |
| `legA-functional.sh`, `legA-functional2.sh` | the functional batches (the leg's name is the argument: `A` or `B`) |
| `leg-load.sh`, `onset.py` | 16 held notes at 48, 96 and 192 kHz; the onset table. Each row prints the card's real rate |
| `legB-install.sh`, `legB-install-resume.sh` | PipeWire and the rebuilt pipewire-jack on the Pi, with the apt hook left out |
| `legB-run.sh`, `legB-load-rerun.sh` | leg B; its 96 and 192 kHz rows again on a dummy card that can do those rates |
| `midiout.py` | a plugin that sends MIDI, in a plugin-hostd of its own |
| `ump_play.c`, `umpprobe.py` | a UMP MIDI 2.0 sequencer device that plays a `ms word0 word1` file; its scenarios |
| `midi2-run.sh` | the MIDI 2.0 run: kernel, the lane's end-to-end tests, real chains with `OMX_CLAP_UMP_INPUT=alsa`, the bridge |
| `midi2-bridge-byhand.sh` | the bridged UMP device wired by hand to `ZynMidiRouter` (zynthian-ui#212) |
| `phprobe.py`, `session.py`, `addcheck.py`, `trace-add.sh`, `jalv_scratch.py` | helpers: talk to plugin-hostd, trace an `add` |

Known faults, left as they were in the run:

- `umpprobe.py --scenario onset2` prints 0 frames: the delay over UMP is not measured by it.
- `midi2-run.sh` part 2 needs `python3-plugin-hostd-client` installed (the lane's tests run `python3 -I`).
- `leg-load.sh.legA`'s way of forcing a rate (a jackd `ExecStart` drop-in) is wrong under PipeWire; `leg-load.sh` here
  sets `JACKD_OPTIONS` instead.

`instrument-proof.py` and `jack-instrument-probe.c`, one folder up, are the earlier probe the run started from.
