Loading a rack: before and after (plugin-hostd#422)
==================================================

**On real workers** (the bench of docs/evidence/pinned-lv2-shared-2026-12-06: AMD Ryzen 7 PRO 8700GE held to cpus 4-7,
JACK2 1.9.22 dummy driver, 256 frames, omx-clap-host 0.38.2, mod-host 0.10.11, 3 repeats), the ms to add a whole rack of
LV2 effects under auto at the Pi's defaults (require_pins 1, first-use, in-process verdicts):

| set | rate | before (8bb30ba1) | after (this lane) | mod-host | omx-clap-host |
|---|---|---|---|---|---|
| cvl8 | 48000 | 335.7 | **75.4** | 140.6 | 260.1 |
| cvl8 | 96000 | 315.1 | **73.6** | 160.3 | 273.2 |
| cvl8 | 192000 | 241.5 | **76.9** | 118.3 | 198.4 |
| cvl16 | 48000 | 611.2 | **153.3** | 407.3 | 528.0 |
| cvl16 | 96000 | 826.1 | **123.9** | 271.7 | 458.2 |
| cvl16 | 192000 | 502.0 | **112.6** | 247.9 | 412.8 |

Most of it is one worker for the rack where there was one per plugin (#421). lane/421 alone, cvl8 at 48000 Hz, 1 repeat:
130.9 ms.

**The daemon's own part of an add** (`tests/add_cost.py --repeats 5`, the fake worker, 7 LV2 plugins of 1 MiB each on a
path of 500 other bundles, every pin a store record, cpus 8-15 of the same host), ms per add:

| tree | place | workers | full | hashing (full - small-bin) | binary read through, first add | manifests read per add |
|---|---|---|---|---|---|---|
| 447's head 8bb30ba1 | own | 7 | 11.08 | 1.35 | 4 opens | 520 each |
| 447's head 8bb30ba1 | auto (`to 1`) | 7 | 18.42 | 6.77 | 4 opens | 521 each |
| lane/452 (#421 + #452) | auto | 1 | 11.26 | 2.69 | 5 opens, 5 reads | 524, 527, 528, 529, 530, 531, 532 |
| this lane | own | 7 | 9.69 | 0.74 | 4 opens, 1 read | 520 each |
| this lane | auto | 1 | **9.44** | **0.19** | 5 opens, 1 read | 524, 526, 526, 526, 526, 526, 526 |

The binary is still opened 4 to 5 times per add (each check opens and stats it) but read through once while it is
unchanged (tests/daemon_test.py a_plugins_files_are_hashed_once_while_they_are_unchanged: 5.00 reads before, 1.00 after,
0 for the next instance). The manifests read per add no longer grow with the rack's size: the n-th member is linked
into the shared world alone.

Not done here: `descriptors_add` and `descriptions_add` still run before the add's reply (verbs.c), and the walk of the
path for a new plugin reads every manifest on it once (#425).
