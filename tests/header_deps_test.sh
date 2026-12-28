#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# A changed header compiles every source that includes it. The lists written by hand missed most: a tree built before a
# change of src/supervisor.h or src/conf.h kept objects of the old one, and the daemon linked from both read one struct with
# two layouts. Asked of make itself, without building (-n, and -W, which takes the header as just changed), on a built tree.
#
#   header_deps_test.sh <make> <target>...
set -u
make=$1
shift
failed=0 pairs=0
# every object of the targets, from the compile lines of a build of all of them
objects=$($make -n -B "$@" 2>/dev/null | sed -n 's/.* -c -o \([^ ]*\.o\) \([^ ]*\.c\).*/\1=\2/p' | sort -u)
[ -n "$objects" ] || { echo "FAIL make -n -B names no object of $*"; exit 1; }
rebuilt=$($make -n "$@" 2>/dev/null | grep -c ' -c -o ')
[ "$rebuilt" = 0 ] || { echo "FAIL the tree is not built: $rebuilt objects of $* are out of date"; exit 1; }
for header in src/*.h include/plugin-hostd/*.h; do
    name=${header#include/} name=${name#src/}
    plan=$($make -n -W "$header" "$@" 2>/dev/null)
    for pair in $objects; do
        object=${pair%=*} source=${pair#*=}
        grep -q "^#include [<\"]$name[>\"]" "$source" || continue
        pairs=$((pairs + 1))
        case $plan in
        *" -c -o $object "*) ;;
        *) echo "FAIL $header changed: $object is not compiled again"; failed=$((failed + 1)) ;;
        esac
    done
done
[ "$pairs" -gt 0 ] || { echo "FAIL no source includes a header"; exit 1; }
[ "$failed" = 0 ] && echo "ok   each of $pairs includes compiles its source again when the header changes"
exit $((failed != 0))
