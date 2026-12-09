#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# plugin-hostd --check=<file> and tools/check-confs.sh, the release check of shipped settings files (the grouping
# planner, design v2.1 §6): a file naming the retired setting grouping is refused, naming it; a file the daemon takes
# is ok; the settings files the documentation tells a user to write are taken; the release check is red on a set that
# ships one refused file among good ones, and on a set that ships none.
set -u
daemon=${1:-./plugin-hostd}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failed=0
check() { if [ "$1" = 0 ]; then echo "ok   $2"; else echo "FAIL $2"; failed=1; fi; }

printf 'require_pins 0\ngrouping on\n' > "$work/retired.conf"
"$daemon" --check="$work/retired.conf" >"$work/out" 2>"$work/err"; rc=$?
check $([ "$rc" = 1 ] && grep -q "retired.conf:2: bad setting 'grouping'" "$work/err" && ! [ -s "$work/out" ] && echo 0 || echo 1) \
  "a file naming grouping is refused, the line and the setting named: rc $rc, $(cat "$work/err")"

printf '# the documented minimum\nrequire_pins 0\n' > "$work/good.conf"
out=$("$daemon" --check="$work/good.conf" 2>"$work/err"); rc=$?
check $([ "$rc" = 0 ] && [ "$out" = "$work/good.conf: ok" ] && echo 0 || echo 1) "a file the daemon takes is ok: rc $rc, $out $(cat "$work/err")"

"$daemon" --check="$work/missing.conf" >/dev/null 2>&1; rc=$?
check $([ "$rc" = 1 ] && echo 0 || echo 1) "a file that cannot be read is refused: rc $rc"

printf 'placement sideways\n' > "$work/value.conf"
"$daemon" --check="$work/value.conf" >/dev/null 2>"$work/err"; rc=$?
check $([ "$rc" = 1 ] && echo 0 || echo 1) "a known setting with a value conf_check refuses is refused: rc $rc, $(cat "$work/err")"

# the settings files the documentation has a user write: each `echo '<lines>' > plugin-hostd.conf` of README.md and docs/
for doc in README.md docs/*.md; do
    sed -n "s/^ *echo [\"']\\(.*\\)[\"'] > plugin-hostd.conf.*/\\1/p" "$doc" | sed "s|^|$doc\t|"
done > "$work/doc-bodies"
check $([ -s "$work/doc-bodies" ] && echo 0 || echo 1) "the documentation has settings files to check"
n=0
while IFS="$(printf '\t')" read -r doc body; do
    n=$((n + 1))
    printf '%b\n' "$body" > "$work/doc-$n.conf"
    "$daemon" --check="$work/doc-$n.conf" >/dev/null 2>"$work/err"
    check $? "the settings file $doc tells a user to write is taken: $body $(cat "$work/err")"
done < "$work/doc-bodies"

mkdir -p "$work/set/etc" "$work/set/zynthian"
cp "$work/good.conf" "$work/set/etc/plugin-hostd.conf"
cp "$work/good.conf" "$work/set/zynthian/plugin-hostd.conf"
out=$(sh tools/check-confs.sh "$daemon" "$work/set" 2>&1); rc=$?
check $([ "$rc" = 0 ] && [ "$(printf '%s\n' "$out" | grep -c '^ok ')" = 2 ] && echo 0 || echo 1) "a set of good files passes the release check: $out"
cp "$work/retired.conf" "$work/set/zynthian/old.conf"
out=$(sh tools/check-confs.sh "$daemon" "$work/set" 2>&1); rc=$?
check $([ "$rc" = 1 ] && printf '%s\n' "$out" | grep -q "^refused $work/set/zynthian/old.conf$" && echo 0 || echo 1) \
  "one shipped file naming grouping makes the release check red, naming it: rc $rc, $out"
mkdir -p "$work/empty"
sh tools/check-confs.sh "$daemon" "$work/empty" >/dev/null 2>&1; rc=$?
check $([ "$rc" = 2 ] && echo 0 || echo 1) "a release check that finds no file is not a pass: rc $rc"

[ "$failed" = 0 ] && echo "check-conf tests ok" || echo "check-conf tests FAILED"
exit $failed
