Lending the reserved core: before (devel 98787792) and after (plugin-hostd#447)
================================================================================

A build host held to four cpus (taskset -c 4-7, AMD Ryzen 7 PRO 8700GE), private JACK2 1.9.22 on the dummy driver, 256
frames, omx-clap-host 0.38.2, require_pins 0, tools/zynthian/voices-cores.py, 3 repeats of 10 s, 2026-12-06. base is
devel 98787792, fix is lane/447-lend-reserved-core. Surge XT 1.3.4: 8 notes over the instances (--notes 8 --total);
omx-test-pool-voice: 4 notes each at 4 instances (--notes 16 --total). xruns are summed over the repeats.

| plugin | placement | build | rate | inst | xruns (3 reps) | DSP % mean | status |
|---|---|---|---|---|---|---|---|
| Surge XT | clap-host | - | 48000 | 1 | 0/0/0 = 0 | 3.1 | ok |
| Surge XT | hostd-auto | base | 48000 | 1 | 0/0/0 = 0 | 2.0 | ok |
| Surge XT | hostd-auto | fix | 48000 | 1 | 0/0/0 = 0 | 2.0 | ok |
| Surge XT | hostd-chain | base | 48000 | 1 | 0/0/0 = 0 | 2.7 | ok |
| Surge XT | hostd-chain | fix | 48000 | 1 | 0/0/0 = 0 | 1.8 | ok |
| Surge XT | hostd-own | base | 48000 | 1 | 0/0/0 = 0 | 2.0 | ok |
| Surge XT | hostd-own | fix | 48000 | 1 | 0/0/0 = 0 | 2.0 | ok |
| Surge XT | hostd-pool | base | 48000 | 1 | 0/0/0 = 0 | 2.1 | ok |
| Surge XT | hostd-pool | fix | 48000 | 1 | 0/0/0 = 0 | 1.9 | ok |
| Surge XT | clap-host | - | 48000 | 2 | 0/0/0 = 0 | 2.7 | ok |
| Surge XT | hostd-auto | base | 48000 | 2 | 0/0/0 = 0 | 2.4 | ok |
| Surge XT | hostd-auto | fix | 48000 | 2 | 0/1/0 = 1 | 2.8 | ok |
| Surge XT | hostd-chain | base | 48000 | 2 | 0/0/0 = 0 | 2.6 | ok |
| Surge XT | hostd-chain | fix | 48000 | 2 | 0/0/0 = 0 | 2.4 | ok |
| Surge XT | hostd-own | base | 48000 | 2 | 0/0/0 = 0 | 1.6 | ok |
| Surge XT | hostd-own | fix | 48000 | 2 | 0/0/0 = 0 | 1.8 | ok |
| Surge XT | hostd-pool | base | 48000 | 2 | 0/0/0 = 0 | 1.6 | ok |
| Surge XT | hostd-pool | fix | 48000 | 2 | 0/0/0 = 0 | 1.6 | ok |
| Surge XT | clap-host | - | 48000 | 4 | 0/0/0 = 0 | 2.3 | ok |
| Surge XT | hostd-auto | base | 48000 | 4 | 0/0/0 = 0 | 3.5 | ok |
| Surge XT | hostd-auto | fix | 48000 | 4 | 0/0/0 = 0 | 4.2 | ok |
| Surge XT | hostd-chain | base | 48000 | 4 | 0/0/0 = 0 | 3.9 | ok |
| Surge XT | hostd-chain | fix | 48000 | 4 | 0/0/0 = 0 | 3.4 | ok |
| Surge XT | hostd-own | base | 48000 | 4 | 0/0/0 = 0 | 3.2 | ok |
| Surge XT | hostd-own | fix | 48000 | 4 | 0/0/0 = 0 | 1.5 | ok |
| Surge XT | hostd-pool | base | 48000 | 4 | 0/0/0 = 0 | 2.0 | ok |
| Surge XT | hostd-pool | fix | 48000 | 4 | 0/0/0 = 0 | 1.6 | ok |
| Surge XT | clap-host | - | 96000 | 1 | 0/0/0 = 0 | 3.6 | ok |
| Surge XT | hostd-auto | base | 96000 | 1 | 0/0/0 = 0 | 3.6 | ok |
| Surge XT | hostd-auto | fix | 96000 | 1 | 0/2/0 = 2 | 3.3 | ok |
| Surge XT | hostd-chain | base | 96000 | 1 | 0/0/0 = 0 | 3.7 | ok |
| Surge XT | hostd-chain | fix | 96000 | 1 | 0/1/0 = 1 | 3.4 | ok |
| Surge XT | hostd-own | base | 96000 | 1 | 0/0/0 = 0 | 3.4 | ok |
| Surge XT | hostd-own | fix | 96000 | 1 | 0/0/0 = 0 | 3.3 | ok |
| Surge XT | hostd-pool | base | 96000 | 1 | 0/0/0 = 0 | 3.4 | ok |
| Surge XT | hostd-pool | fix | 96000 | 1 | 0/0/0 = 0 | 3.4 | ok |
| Surge XT | clap-host | - | 96000 | 2 | 3/0/0 = 3 | 3.2 | ok |
| Surge XT | hostd-auto | base | 96000 | 2 | 0/0/0 = 0 | 4.3 | ok |
| Surge XT | hostd-auto | fix | 96000 | 2 | 0/0/0 = 0 | 4.1 | ok |
| Surge XT | hostd-chain | base | 96000 | 2 | 0/0/0 = 0 | 5.2 | ok |
| Surge XT | hostd-chain | fix | 96000 | 2 | 0/0/0 = 0 | 4.1 | ok |
| Surge XT | hostd-own | base | 96000 | 2 | 0/0/0 = 0 | 2.7 | ok |
| Surge XT | hostd-own | fix | 96000 | 2 | 0/0/0 = 0 | 2.6 | ok |
| Surge XT | hostd-pool | base | 96000 | 2 | 0/0/0 = 0 | 2.9 | ok |
| Surge XT | hostd-pool | fix | 96000 | 2 | 0/0/0 = 0 | 2.9 | ok |
| Surge XT | clap-host | - | 96000 | 4 | 0/0/0 = 0 | 2.7 | ok |
| Surge XT | hostd-auto | base | 96000 | 4 | 0/0/0 = 0 | 5.6 | ok |
| Surge XT | hostd-auto | fix | 96000 | 4 | 0/0/0 = 0 | 5.7 | ok |
| Surge XT | hostd-chain | base | 96000 | 4 | 0/0/0 = 0 | 6.1 | ok |
| Surge XT | hostd-chain | fix | 96000 | 4 | 0/0/0 = 0 | 5.6 | ok |
| Surge XT | hostd-own | base | 96000 | 4 | 0/0/0 = 0 | 3.8 | ok |
| Surge XT | hostd-own | fix | 96000 | 4 | 0/0/0 = 0 | 2.8 | ok |
| Surge XT | hostd-pool | base | 96000 | 4 | 0/0/0 = 0 | 3.7 | ok |
| Surge XT | hostd-pool | fix | 96000 | 4 | 0/0/0 = 0 | 2.8 | ok |
| Surge XT | clap-host | - | 192000 | 1 | 0/0/0 = 0 | 6.0 | ok |
| Surge XT | hostd-auto | base | 192000 | 1 | 0/0/0 = 0 | 5.8 | ok |
| Surge XT | hostd-auto | fix | 192000 | 1 | 0/0/2 = 2 | 5.9 | ok |
| Surge XT | hostd-chain | base | 192000 | 1 | 0/0/0 = 0 | 6.0 | ok |
| Surge XT | hostd-chain | fix | 192000 | 1 | 0/0/0 = 0 | 5.9 | ok |
| Surge XT | hostd-own | base | 192000 | 1 | 0/0/0 = 0 | 6.0 | ok |
| Surge XT | hostd-own | fix | 192000 | 1 | 4/0/0 = 4 | 5.9 | ok |
| Surge XT | hostd-pool | base | 192000 | 1 | 0/0/0 = 0 | 6.0 | ok |
| Surge XT | hostd-pool | fix | 192000 | 1 | 1/0/0 = 1 | 5.9 | ok |
| Surge XT | clap-host | - | 192000 | 2 | 1/0/0 = 1 | 5.4 | ok |
| Surge XT | hostd-auto | base | 192000 | 2 | 0/0/0 = 0 | 5.6 | ok |
| Surge XT | hostd-auto | fix | 192000 | 2 | 0/2/0 = 2 | 5.7 | ok |
| Surge XT | hostd-chain | base | 192000 | 2 | 0/0/0 = 0 | 5.7 | ok |
| Surge XT | hostd-chain | fix | 192000 | 2 | 0/0/0 = 0 | 5.8 | ok |
| Surge XT | hostd-own | base | 192000 | 2 | 0/0/0 = 0 | 4.8 | ok |
| Surge XT | hostd-own | fix | 192000 | 2 | 0/0/0 = 0 | 4.6 | ok |
| Surge XT | hostd-pool | base | 192000 | 2 | 0/0/0 = 0 | 4.9 | ok |
| Surge XT | hostd-pool | fix | 192000 | 2 | 0/0/0 = 0 | 4.9 | ok |
| Surge XT | clap-host | - | 192000 | 4 | 11/1/27 = 39 | 5.3 | ok |
| Surge XT | hostd-auto | base | 192000 | 4 | 0/0/0 = 0 | 8.8 | ok |
| Surge XT | hostd-auto | fix | 192000 | 4 | 0/0/0 = 0 | 8.7 | ok |
| Surge XT | hostd-chain | base | 192000 | 4 | 0/0/0 = 0 | 8.7 | ok |
| Surge XT | hostd-chain | fix | 192000 | 4 | 0/0/0 = 0 | 8.7 | ok |
| Surge XT | hostd-own | base | 192000 | 4 | 0/0/0 = 0 | 6.1 | ok |
| Surge XT | hostd-own | fix | 192000 | 4 | 0/0/0 = 0 | 4.9 | ok |
| Surge XT | hostd-pool | base | 192000 | 4 | 0/0/0 = 0 | 5.4 | ok |
| Surge XT | hostd-pool | fix | 192000 | 4 | 0/0/0 = 0 | 4.9 | ok |
| pool-voice | clap-host | - | 48000 | 4 | 0/0/0 = 0 | 13.9 | ok |
| pool-voice | hostd-auto | base | 48000 | 4 | 0/0/0 = 0 | 43.3 | ok |
| pool-voice | hostd-auto | fix | 48000 | 4 | 0/0/0 = 0 | 42.5 | ok |
| pool-voice | hostd-chain | base | 48000 | 4 | 0/0/0 = 0 | 42.6 | ok |
| pool-voice | hostd-chain | fix | 48000 | 4 | 0/0/0 = 0 | 43.3 | ok |
| pool-voice | hostd-own | base | 48000 | 4 | 0/0/0 = 0 | 20.8 | ok |
| pool-voice | hostd-own | fix | 48000 | 4 | 0/0/0 = 0 | 13.7 | ok |
| pool-voice | hostd-pool | base | 48000 | 4 | 0/0/0 = 0 | 23.2 | ok |
| pool-voice | hostd-pool | fix | 48000 | 4 | 0/0/0 = 0 | 14.0 | ok |
| pool-voice | clap-host | - | 96000 | 4 | 0/0/0 = 0 | 25.7 | ok |
| pool-voice | hostd-auto | base | 96000 | 4 | 0/1/0 = 1 | 78.7 | ok |
| pool-voice | hostd-auto | fix | 96000 | 4 | 1/0/0 = 1 | 77.9 | ok |
| pool-voice | hostd-chain | base | 96000 | 4 | 0/0/0 = 0 | 75.5 | ok |
| pool-voice | hostd-chain | fix | 96000 | 4 | 28/0/1 = 29 | 81.5 | ok |
| pool-voice | hostd-own | base | 96000 | 4 | 0/0/0 = 0 | 42.2 | ok |
| pool-voice | hostd-own | fix | 96000 | 4 | 0/0/0 = 0 | 25.2 | ok |
| pool-voice | hostd-pool | base | 96000 | 4 | 0/0/0 = 0 | 41.0 | ok |
| pool-voice | hostd-pool | fix | 96000 | 4 | 0/0/0 = 0 | 25.5 | ok |
| pool-voice | clap-host | - | 192000 | 4 | 5/0/0 = 5 | 39.4 | ok |
| pool-voice | hostd-auto | base | 192000 | 4 | 1374/1117/1334 = 3825 | 1.0 | ok |
| pool-voice | hostd-auto | fix | 192000 | 4 | 1346/1051/8 = 2405 | 26.7 | ok |
| pool-voice | hostd-chain | base | 192000 | 4 | 2/852/6 = 860 | 50.7 | ok |
| pool-voice | hostd-chain | fix | 192000 | 4 | 3/796/5 = 804 | 50.6 | ok |
| pool-voice | hostd-own | base | 192000 | 4 | 9/5/8 = 22 | 80.1 | ok |
| pool-voice | hostd-own | fix | 192000 | 4 | 0/0/0 = 0 | 40.1 | ok |
| pool-voice | hostd-pool | base | 192000 | 4 | 1/2/0 = 3 | 77.0 | ok |
| pool-voice | hostd-pool | fix | 192000 | 4 | 0/0/0 = 0 | 42.1 | ok |

The runner, for each placement and build:

    #!/bin/sh
    # run.sh <build dir under /w> <outdir under /w/out> <cpus> <rates> <hosts> [extra voices-cores args...]
    # hosts: clap-host hostd-own hostd-chain hostd-pool hostd-auto hostd-none (own with placement none)
    b=$1 o=$2 cpus=$3 rates=$4 hosts=$5; shift 5
    SURGE=${URI:-"clap:/usr/lib64/clap/Surge_XT.clap#org.surge-synth-team.surge-xt"}
    export PATH=/w/$b:$PATH INSTRUMENT_PROBE=/w/probe/jack-instrument-probe
    for r in $rates; do for h in $hosts; do
      out=/w/out/$o/$h-$r; mkdir -p $out
      case $h in
        clap-host) args="--host clap-host";;
        hostd-none) args="--host hostd --place own --hostd-conf 'placement none'";;
        hostd-*) args="--host hostd --place ${h#hostd-}";;
      esac
      eval taskset -c $cpus python3 -I /w/$b/tools/zynthian/voices-cores.py --out $out --name "\"Surge $h $r\"" --uri "$SURGE" \
         --instances 1,2,4 --rate $r --frames 256 $args "$@" > $out/run.log 2>&1
      pkill -x jackd; pkill -x plugin-hostd; pkill -x omx-clap-host; sleep 1
    done; done
