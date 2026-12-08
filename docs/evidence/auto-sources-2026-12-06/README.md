auto with no cost known: a rack of instruments before and after (plugin-hostd#452)
=================================================================================

A build host held to four cpus (taskset -c 4-7, AMD Ryzen 7 PRO 8700GE), private JACK2 1.9.22 on the dummy driver, 256
frames, omx-clap-host 0.38.2, mod-host 0.10.11, require_pins 0 (as #452 was found), tools/zynthian/voices-cores.py
--instances 4 --notes 16 --total (4 notes each), 3 repeats of 10 s, 2026-12-06. Each row is 4 instances of one plugin
added `to 1` of one rack. before is lane/421-pinned-lv2-shared (auto chains every member whose cost is unknown), after is
lane/452-auto-sources-side-by-side; own (a worker each), omx-clap-host (one process, a client each) and mod-host (LV2 only)
run once. xruns are summed over the repeats; DSP % is JACK's load, the mean of the repeats; PSS is the host's and its
workers'; add s is the seconds of the four adds.

Plugins: omx-test-pool-voice (pv, CLAP, omx-plugins 0.22.11 test build), Surge XT 1.3.4 (CLAP), mda Piano (LV2,
lv2-mdala-plugins 1.2.12), Odin 2 2.4.1 (LV2).

auto after places the first instance at the head of the rack's chain and the other three in pool:rack1, one worker: 3
processes (daemon, chain, pool) where before had 2 (daemon, chain) and own 5.

| plugin | rate | host | xruns | DSP % | PSS MB | processes | add s | status |
|---|---|---|---|---|---|---|---|---|
| mda | 48000 | auto, before | 0/0/0 = 0 | 1.2 | 8.7 | 2 | 0.22 | ok |
| mda | 48000 | auto, after | 0/0/0 = 0 | 1.0 | 11.0 | 3 | 0.29 | ok |
| mda | 48000 | own | 0/0/0 = 0 | 0.8 | 15.8 | 5 | 0.31 | ok |
| mda | 48000 | clap-host | 0/0/0 = 0 | 1.0 | 5.4 | 1 | 0.25 | ok |
| mda | 48000 | mod-host | 0/0/0 = 0 | 1.2 | 20.9 | 1 | 0.18 | ok |
| mda | 96000 | auto, before | 0/0/0 = 0 | 1.4 | 7.8 | 2 | 0.19 | ok |
| mda | 96000 | auto, after | 0/0/0 = 0 | 1.2 | 10.6 | 3 | 0.25 | ok |
| mda | 96000 | own | 0/0/0 = 0 | 1.3 | 15.8 | 5 | 0.26 | ok |
| mda | 96000 | clap-host | 0/0/0 = 0 | 1.2 | 5.2 | 1 | 0.22 | ok |
| mda | 96000 | mod-host | 4/0/0 = 4 | 2.4 | 21.1 | 1 | 0.18 | ok |
| mda | 192000 | auto, before | 0/0/0 = 0 | 2.3 | 8.2 | 2 | 0.19 | ok |
| mda | 192000 | auto, after | 0/0/0 = 0 | 2.1 | 11.2 | 3 | 0.25 | ok |
| mda | 192000 | own | 0/0/0 = 0 | 2.2 | 16.9 | 5 | 0.25 | ok |
| mda | 192000 | clap-host | 0/0/0 = 0 | 2.2 | 5.6 | 1 | 0.21 | ok |
| mda | 192000 | mod-host | 19/1/0 = 20 | 4.0 | 19.8 | 1 | 0.18 | ok |
| odin | 48000 | auto, before | 0/0/0 = 0 | 11.1 | 206.6 | 2 | 1.00 | ok |
| odin | 48000 | auto, after | 0/0/0 = 0 | 3.2 | 210.2 | 3 | 1.05 | ok |
| odin | 48000 | own | 0/0/0 = 0 | 3.7 | 216.1 | 5 | 1.09 | ok |
| odin | 48000 | clap-host | 0/0/0 = 0 | 3.6 | 203.4 | 1 | 0.98 | ok |
| odin | 48000 | mod-host | 0/0/0 = 0 | 4.2 | 219.3 | 1 | 0.92 | ok |
| odin | 96000 | auto, before | 0/0/0 = 0 | 19.9 | 207.7 | 2 | 1.03 | ok |
| odin | 96000 | auto, after | 0/0/0 = 0 | 6.5 | 211.3 | 3 | 1.04 | ok |
| odin | 96000 | own | 0/0/0 = 0 | 6.6 | 217.3 | 5 | 1.06 | ok |
| odin | 96000 | clap-host | 0/4/0 = 4 | 6.8 | 204.6 | 1 | 0.85 | ok |
| odin | 96000 | mod-host | 0/1/0 = 1 | 8.6 | 220.0 | 1 | 1.02 | ok |
| odin | 192000 | auto, before | 5/8/0 = 13 | 34.1 | 213.0 | 2 | 0.97 | ok |
| odin | 192000 | auto, after | 0/3/0 = 3 | 14.0 | 214.9 | 3 | 1.09 | ok |
| odin | 192000 | own | 0/0/0 = 0 | 14.4 | 220.6 | 5 | 1.17 | ok |
| odin | 192000 | clap-host | 0/0/11 = 11 | 13.0 | 207.8 | 1 | 0.92 | ok |
| odin | 192000 | mod-host | 0/0/0 = 0 | 18.4 | 222.3 | 1 | 1.25 | ok |
| pv | 48000 | auto, before | 0/0/0 = 0 | 43.2 | 9.3 | 2 | 0.16 | ok |
| pv | 48000 | auto, after | 0/0/0 = 0 | 13.9 | 11.0 | 3 | 0.21 | ok |
| pv | 48000 | own | 0/0/0 = 0 | 13.8 | 14.6 | 5 | 0.23 | ok |
| pv | 48000 | clap-host | 0/0/0 = 0 | 13.9 | 6.1 | 1 | 0.20 | ok |
| pv | 96000 | auto, before | 0/1/1 = 2 | 77.3 | 8.3 | 2 | 0.15 | ok |
| pv | 96000 | auto, after | 0/0/0 = 0 | 26.2 | 9.9 | 3 | 0.22 | ok |
| pv | 96000 | own | 0/0/0 = 0 | 26.2 | 12.9 | 5 | 0.23 | ok |
| pv | 96000 | clap-host | 0/0/0 = 0 | 25.7 | 5.5 | 1 | 0.19 | ok |
| pv | 192000 | auto, before | 769/1223/847 = 2839 | 1.8 | 8.4 | 2 | 0.15 | ok |
| pv | 192000 | auto, after | 0/0/0 = 0 | 39.6 | 10.3 | 3 | 0.23 | ok |
| pv | 192000 | own | 0/0/0 = 0 | 40.1 | 13.2 | 5 | 0.23 | ok |
| pv | 192000 | clap-host | 0/0/0 = 0 | 38.9 | 5.5 | 1 | 0.18 | ok |
| surge | 48000 | auto, before | 0/0/0 = 0 | 4.4 | 86.1 | 2 | 0.64 | ok |
| surge | 48000 | auto, after | 0/0/0 = 0 | 2.3 | 95.3 | 3 | 0.73 | ok |
| surge | 48000 | own | 0/0/0 = 0 | 2.2 | 113.6 | 5 | 0.81 | ok |
| surge | 48000 | clap-host | 0/0/0 = 0 | 2.3 | 82.5 | 1 | 0.58 | ok |
| surge | 96000 | auto, before | 0/0/0 = 0 | 5.8 | 84.6 | 2 | 0.62 | ok |
| surge | 96000 | auto, after | 3/0/0 = 3 | 4.0 | 94.8 | 3 | 0.70 | ok |
| surge | 96000 | own | 0/0/0 = 0 | 3.9 | 113.5 | 5 | 0.77 | ok |
| surge | 96000 | clap-host | 0/0/0 = 0 | 3.3 | 82.1 | 1 | 0.56 | ok |
| surge | 192000 | auto, before | 0/2/0 = 2 | 8.5 | 84.5 | 2 | 0.67 | ok |
| surge | 192000 | auto, after | 0/1/0 = 1 | 6.4 | 95.0 | 3 | 0.71 | ok |
| surge | 192000 | own | 0/0/0 = 0 | 6.6 | 113.8 | 5 | 0.78 | ok |
| surge | 192000 | clap-host | 1/0/0 = 1 | 6.1 | 82.5 | 1 | 0.55 | ok |
