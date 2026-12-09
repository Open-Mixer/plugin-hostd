#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# check-confs.sh <plugin-hostd> <file or directory> ...: the release check of the settings files a package set ships
# (the grouping planner, design v2.1 §6, ruled 2026-12-08: a retired setting is refused at once, with no release that
# reads it and warns, so a set whose shipped settings file names a setting the daemon does not know is not released).
# Every file named, and every file under a directory named whose name ends in .conf, is read by
# `<plugin-hostd> --check=<file>`, the daemon's own reading of a settings file.
# PRE: <plugin-hostd> is the daemon of the set. POST: exit 0 when every file is taken; 1 when any is refused, one line
# "refused <file>" each, the daemon's reason above it; 2 for no file to check (a release that checked nothing is no
# check).
set -u
daemon=${1:?usage: check-confs.sh <plugin-hostd> <file or directory> ...}
shift
list=$(mktemp)
trap 'rm -f "$list"' EXIT
for arg in "$@"; do
    if [ -d "$arg" ]; then
        find "$arg" -type f -name '*.conf' | sort >> "$list"
    else
        printf '%s\n' "$arg" >> "$list"
    fi
done
if [ ! -s "$list" ]; then
    echo "check-confs: no settings file to check in: $*" >&2
    exit 2
fi
failed=0
while IFS= read -r f; do
    if "$daemon" --check="$f" >/dev/null; then
        echo "ok      $f"
    else
        echo "refused $f"
        failed=1
    fi
done < "$list"
exit $failed
