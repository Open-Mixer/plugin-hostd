Pinned LV2 plugins in a shared worker: a rack under auto before and after (plugin-hostd#421)
==========================================================================================

A build host held to four cpus (taskset -c 4-7, AMD Ryzen 7 PRO 8700GE), private JACK2 1.9.22 on the dummy driver, 256
frames, omx-clap-host 0.38.2 (the lv2_worker), mod-host 0.10.11, `bench/run.sh --scenarios cvl8,cvl16 --modes auto
--stress none --repeats 3 --window 10`, 2026-12-06. cvl8 and cvl16 are 8 and 16 LV2 effects in series (omx-comp,
omx-delay, omx-drive, omx-plugins 0.22.11). plugin-hostd (H2) runs auto as the Zynthian Pi's defaults do: require_pins 1,
pin_mode first-use, an in-process verdict for every plugin (the bench's planner rows, the pin store of a qualification).
H1 is omx-clap-host alone, one process; H3 is mod-host. Each cell is the median of 3 repeats; add is the ms of the whole
rack's adds.

before is lane/447-lend-reserved-core 8bb30ba1 (auto places every pinned LV2 plugin own: not-qualified-shared); after is
the top of this lane's stack, lane/422-rack-load-time, whose placement of an LV2 effects rack is this branch's: one
worker, the members chained in a world of their bundles. This branch alone, cvl8 at 48000 Hz, 1 repeat: 3.93 % DSP,
30.7 MB, 130.9 ms, 1 worker.

| set | rate | H2 auto before | H2 auto after | H1 omx-clap-host | H3 mod-host |
|---|---|---|---|---|---|
| cvl8 | 48000 | 6.45 %, 117.0 MB, 335.7 ms, 8 workers | **2.87 %, 30.3 MB, 75.4 ms**, 1 worker | 4.89 %, 23.3 MB, 260.1 ms | 3.87 %, 40.9 MB, 140.6 ms |
| cvl8 | 96000 | 13.08 %, 116.9 MB, 315.1 ms | **6.24 %, 30.3 MB, 73.6 ms** | 13.03 %, 23.3 MB, 273.2 ms | 13.03 %, 40.8 MB, 160.3 ms |
| cvl8 | 192000 | 12.52 %, 117.8 MB, 241.5 ms | **8.87 %, 30.5 MB, 76.9 ms** | 12.50 %, 23.4 MB, 198.4 ms | 10.95 %, 40.8 MB, 118.3 ms |
| cvl16 | 48000 | 10.69 %, 224.2 MB, 611.2 ms, 16 workers | **7.41 %, 37.2 MB, 153.3 ms**, 1 worker | 7.21 %, 30.8 MB, 528.0 ms | 10.76 %, 47.6 MB, 407.3 ms |
| cvl16 | 96000 | 27.67 %, 224.6 MB, 826.1 ms | **10.56 %, 37.1 MB, 123.9 ms** | 20.65 %, 30.9 MB, 458.2 ms | 16.51 %, 47.7 MB, 271.7 ms |
| cvl16 | 192000 | 23.47 %, 225.5 MB, 502.0 ms | **15.84 %, 37.1 MB, 112.6 ms** | 20.94 %, 30.8 MB, 412.8 ms | 22.52 %, 47.6 MB, 247.9 ms |

No cell had an xrun. After, plugin-hostd has the lowest DSP load and the shortest load of the four in every cell but
cvl16 at 48000 Hz (7.41 % against omx-clap-host's 7.21 %), and less memory than mod-host in every cell; omx-clap-host
alone, with no daemon, stays 6 to 7 MB under it. The cvl8 cell at 192000 Hz was measured again after its first run's
JACK server did not answer (`jack_lsp` timed out), a harness failure, not a row.
