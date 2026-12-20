#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""The daemon tests that read the qualification store, derived from the suite's own source.

Usage: store_tests.py <suite.py>            print the names, one a line
       store_tests.py --self-test           the derivation on a planted suite, both ways

A store test is a test (a function the suite registers with @test) that writes a store for its daemon through
tests/qual_fixture.py: its body, or a function, method or class (its __init__) it calls by name, at any depth, uses the
module qual_fixture. The list is never kept by hand: a test that starts writing a store is in it the day it does (plugin-hostd-store-tests
runs exactly these over a consumer's reader; owner ruling 2026-12-17, "ship prebuilt tests"). A function is matched by
its bare name, so a helper and a method of one name are one; that can only add a test, never lose one.
"""
import ast
import sys

MODULE = "qual_fixture"


def _calls(node):
    """(uses the module directly, the bare names it calls) for the body of one function"""
    direct, called = False, set()
    for n in ast.walk(node):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == MODULE:
            direct = True
        elif isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                called.add(f.id)
            elif isinstance(f, ast.Attribute):
                called.add(f.attr)
    return direct, called


def names(source):
    """Pre: source is the text of a suite. Post: its store tests, in the suite's order."""
    tree = ast.parse(source)
    funcs = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            direct, called = _calls(n)
        elif isinstance(n, ast.ClassDef):
            # a class is called to make one: calling it runs its __init__
            inits = [m for m in n.body if isinstance(m, ast.FunctionDef) and m.name == "__init__"]
            direct, called = _calls(inits[0]) if inits else (False, set())
        else:
            continue
        d0, c0 = funcs.get(n.name, (False, set()))
        funcs[n.name] = (d0 or direct, c0 | called)
    reach = {name for name, (direct, _) in funcs.items() if direct}
    grew = True
    while grew:
        grew = False
        for name, (_, called) in funcs.items():
            if name not in reach and called & reach:
                reach.add(name)
                grew = True
    tests = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)
             and any(isinstance(d, ast.Name) and d.id == "test" for d in n.decorator_list)]
    out = [t for t in tests if t in reach]
    assert all(t in tests for t in out)
    return out


PLANTED = '''
import qual_fixture
def test(fn):
    return fn
def write_store(path):
    qual_fixture.build(path, [])
class Plugins:
    def store(self):
        write_store("x")
class Gate:
    def __init__(self):
        write_store("z")
@test
def direct():
    qual_fixture.build_pins("x", [])
@test
def through_a_method():
    p = Plugins()
    p.store()
@test
def through_a_constructor():
    Gate()
@test
def no_store():
    return 1
def not_a_test():
    write_store("y")
'''


def self_test():
    """the derivation finds a direct use and one through a method or a constructor, and leaves out a test with no store and a helper"""
    got = names(PLANTED)
    if got != ["direct", "through_a_method", "through_a_constructor"]:
        sys.exit("FAIL store_tests self-test: %s" % got)
    # the sabotage arm: with the module renamed nothing is found, so an empty answer is the derivation's, not a blind one
    if names(PLANTED.replace("qual_fixture.", "other.")):
        sys.exit("FAIL store_tests self-test: a suite that never writes a store has store tests")
    print("ok   store_tests: a direct use and one through a method or a constructor are found; a test with no store is not")


def main(argv):
    """print the store tests of the suite named on the command line, or run the self-test"""
    if len(argv) != 2:
        sys.exit(__doc__)
    if argv[1] == "--self-test":
        self_test()
        return
    with open(argv[1], encoding="utf-8") as f:
        found = names(f.read())
    if not found:
        sys.exit("FAIL %s: no store test found; nothing would be run" % argv[1])
    print("\n".join(found))


if __name__ == "__main__":
    main(sys.argv)
