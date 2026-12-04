#!/bin/bash
# trace-add.sh <snapshot.zss> <out.txt>: Zynthian restarted on that snapshot with the plugin daemon traced from its
# start (process starts, exits, replies): what the daemon does with the add.
old=$(pgrep -x plugin-hostd); systemctl stop zynthian; sleep 2
cp "$1" /zynthian/zynthian-my-data/snapshots/last_state.zss
systemctl start zynthian &
for i in $(seq 400); do p=$(pgrep -x plugin-hostd); [ -n "$p" ] && [ "$p" != "$old" ] && break; sleep 0.05; done
timeout ${3:-60} strace -f -tt -p $p -s 300 -e trace=execve,execveat,clone,clone3,vfork,sendto,exit_group,kill -o "$2" 2>/dev/null
grep -a -v -E "EAGAIN|CLONE_THREAD" "$2" | sed -n "/z4 /,\$p" | head -${4:-25} | cut -c1-360
