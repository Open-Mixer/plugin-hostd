# SPDX-License-Identifier: GPL-3.0-or-later
# $HOME and $XDG_STATE_HOME are read in one place, src/home.h (CSD-A5): home_dir(), home_state_dir(), home_is_tilde(),
# home_entry() and home_state_path(). No other C file of the daemon or its tools reads either variable, tests a "~" entry
# of a folder list with a test of its own, or spells the per-user state folder (plugin-hostd-protocol's
# PHD_DIR_USER_STATE_HOME) as a literal. Three copies of the "~" expansion (conf.c, main.c, pins.c) and three of the state
# path (descriptors.c, history.c, pins.c) were folded into it; a copy that comes back drifts (two of them wrote
# ".local/state" by hand beside the protocol's name for it).
#
#   python3 tests/no_home_read.py [<tree>]     red on any copy in the tree (default: this one)
#   python3 tests/no_home_read.py --self-test  each shape of copy planted in a scratch tree must be red, and a call of
#                                              the helper must not be
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME_H = os.path.join("src", "home.h")

MARKS = [
    (re.compile(r'getenv\s*\(\s*"HOME"\s*\)'), 'a read of $HOME of its own (home_dir())'),
    (re.compile(r'getenv\s*\(\s*"XDG_STATE_HOME"\s*\)'), 'a read of $XDG_STATE_HOME of its own (home_state_dir())'),
    (re.compile(r'"[^"\n]*\.local/state'), 'the per-user state folder as a literal (PHD_DIR_USER_STATE_HOME, home_state_path())'),
    (re.compile(r"\[0\]\s*==\s*'~'"), 'a "~" entry tested by hand (home_is_tilde(), home_entry())'),
]
# Standing, by name, until its own change: main()'s default settings file ($XDG_CONFIG_HOME, else $HOME/.config). Folding
# it touches main(), which then owes the whole contract the ratchet asks of a touched function. A
# standing entry that is gone fails too, so the list only shrinks.
STANDING = {"src/main.c: a read of $HOME of its own (home_dir())"}
# where the marks are looked for: the daemon's and its tools' C files (a test sets $HOME for the program it runs)
SCANNED = ("src", "tools")
SUFFIXES = (".c", ".h")


def c_files(tree):
    out = []
    for d in SCANNED:
        for base, _, files in os.walk(os.path.join(tree, d)):
            for f in sorted(files):
                rel = os.path.relpath(os.path.join(base, f), tree)
                if rel.endswith(SUFFIXES) and rel != HOME_H:
                    out.append(rel)
    return sorted(out)


def strip_comments(text):
    """the text with its C comments blanked, lines kept"""
    return re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)


def copies(tree):
    """every 'path:line: what' of a HOME read outside src/home.h, the standing ones left out"""
    found = []
    for rel in c_files(tree):
        with open(os.path.join(tree, rel), encoding="utf-8", errors="replace") as f:
            text = strip_comments(f.read())
        for rx, what in MARKS:
            for m in rx.finditer(text):
                found.append("%s:%d: %s" % (rel, text.count("\n", 0, m.start()) + 1, what))
    return found


def unstanding(found):
    """the copies no standing entry names, and the standing entries no copy is left for"""
    keys = {re.sub(r":\d+:", ":", f) for f in found}
    return [f for f in found if re.sub(r":\d+:", ":", f) not in STANDING], sorted(STANDING - keys)


# each shape a file of this tree carried before home.h, and the call that must not be red
PLANTS = [
    ("src/old_conf.c", "conf.c's expand_home read of $HOME",
     'static int expand_home(char *list, size_t size)\n{\n    const char *home = getenv("HOME"), *c = list;\n    return home != 0;\n}\n'),
    ("src/old_history.c", "history.c's path_of state path",
     'static const char *path_of(char *p, size_t n)\n{\n    const char *state = getenv("XDG_STATE_HOME");\n'
     '    snprintf(p, n, "%s/.local/state/history", state);\n    return p;\n}\n'),
    ("tools/old_literal.c", "a state folder typed by hand",
     'static const char *where = "/home/u/.local/state/omx";\n'),
    ("src/old_pins.c", "pins.c's inside_declared tilde test",
     'static int tilde(const char *c, size_t n)\n{\n    return c[0] == \'~\' && (n == 1 || c[1] == \'/\');\n}\n'),
]
NOT_A_MARK = ("src/caller.c", "a call of the helper",
              '#include "home.h"\n/* getenv("HOME") is home.h\'s, in prose */\n'
              'static int f(char *o, size_t n) { return home_state_path(o, n, "x") || !home_dir(); }\n')


def self_test():
    failed = 0
    work = tempfile.mkdtemp(prefix="no-home-read.")
    try:
        tree = os.path.join(work, "t")
        for d in SCANNED:
            src = os.path.join(ROOT, d)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(tree, d), ignore=shutil.ignore_patterns("*.o", "__pycache__"))
        if unstanding(copies(tree))[0]:
            print("FAIL self-test: the copy of the tree as it is is red: %s" % unstanding(copies(tree))[0])
            return 1
        for rel, what, text in PLANTS + [NOT_A_MARK]:
            path = os.path.join(tree, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
            hits = [l for l in copies(tree) if l.startswith(rel + ":")]
            want = (rel, what, text) != NOT_A_MARK
            if bool(hits) == want:
                print("ok   self-test: %s planted as %s is %s" % (what, rel, "red" if want else "not a mark"))
            else:
                print("FAIL self-test: %s planted as %s is %s" % (what, rel, "not seen" if want else "red: %s" % hits))
                failed += 1
            os.unlink(path)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 1 if failed else 0


def main():
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    tree = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ROOT
    found, gone = unstanding(copies(tree))
    for l in found:
        print("FAIL a HOME read of its own, not <%s>: %s" % (HOME_H, l))
    for l in gone:
        print("FAIL a standing entry with no copy left: take it out of STANDING: %s" % l)
    if found or gone:
        return 1
    print("ok   $HOME and $XDG_STATE_HOME are read in %s alone: %d C files carry no copy but the %d standing (%s)"
          % (HOME_H, len(c_files(tree)), len(STANDING), "; ".join(sorted(STANDING))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
