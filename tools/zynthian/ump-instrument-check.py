#!/usr/bin/env python3
"""The judgement of ump-instrument-proof.py's windows.tsv (#363): one line per check, ok or FAIL; exit 1 on a FAIL.

    ump-instrument-check.py <windows.tsv> <name>=pernote|midi1 [...]

pernote: the plugin takes CLAP notes (Surge XT), so a MIDI 2.0 per-note pitch bend reaches it as TUNING of its note.
midi1: the plugin reads MIDI 1.0 only (Pianoteq's LV2), so it gets the UMP downgraded and the per-note bend has no form.
For every rate and plugin in the file:
- each take ran with no xrun of the server (else the windows are no measurement: the device plays in wall-clock time);
- every window sounds (a level, a pitch);
- bend_other: the +12 semitone bend of key 70, not playing, leaves key 69 at the pitch it had (v8000);
- bend_own: the same bend of key 69 doubles its pitch (pernote), or leaves it (midi1), within 1 %;
- chan_bend: the channel bend to the top raises key 69 (the plugin's own range: 2 semitones on both, 493.9 Hz);
- the MIDI 1.0 path is exact: every window of the ump run reads the midi1 run's level within 0.1 dB and its pitch
  within 0.5 %, but bend_own on a pernote plugin, which only the ump run can play.
The level of v8000 against v81ff is not judged: Surge XT's default patch takes no velocity, and Pianoteq's second
strike rings over what the first left in the strings (the two paths agree on both, which is what is judged).
"""
import collections
import math
import sys

fails = 0


def check(ok, what):
    """one check's line, ok or FAIL, and its count.

    PRE: none.
    POST: one line printed; fails is one more when ok is false.
    """
    global fails
    print(("ok   " if ok else "FAIL ") + what)
    fails += 0 if ok else 1


def near(a, b, rel):
    """whether a is within rel of b, both finite.

    PRE: rel >= 0.
    POST: True exactly when a and b are finite and |a - b| <= rel * max(|b|, 1e-9); nothing is written.
    """
    assert rel >= 0
    return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= rel * max(abs(b), 1e-9)


def main():
    """the judgement of the windows.tsv sys.argv[1] names, for the kinds sys.argv[2:] give.

    PRE: none (a missing argument or file is a traceback, as any reader's).
    POST: one line per check and a summary printed; 0 when none failed, else 1.
    """
    kinds = dict(a.split("=", 1) for a in sys.argv[2:])
    w = collections.defaultdict(dict)
    for line in open(sys.argv[1]):
        rate, name, mode, win, peak, rms, hz, xruns = line.split("\t")
        w[(rate, name, mode)][win] = (float(peak), float(rms), float(hz), float(xruns))
    seen = sorted({(r, n) for r, n, _ in w})
    check(bool(seen), "windows read from %s" % sys.argv[1])
    for rate, name in seen:
        kind = kinds.get(name)
        if kind not in ("pernote", "midi1"):
            check(False, "%s: no kind given (pernote or midi1)" % name)
            continue
        u, m = w.get((rate, name, "ump"), {}), w.get((rate, name, "midi1"), {})
        tag = "%s Hz %s" % (rate, name)
        for mode, runs in (("ump", u), ("midi1", m)):
            # a take the server xran in is no measurement: the device plays in wall-clock time, the take in frames
            x = runs.get("v8000", (0, 0, 0, float("nan")))[3]
            check(x == 0, "%s %s: the take ran with no xrun (%s)" % (tag, mode, x))
            for win in ("v8000", "v81ff", "bend_other", "bend_own", "chan_bend"):
                peak, rms, hz, _ = runs.get(win, (float("-inf"),) * 4)
                check(math.isfinite(rms) and hz > 20, "%s %s %s sounds (rms %.1f dBFS, %.1f Hz)" % (tag, mode, win, rms, hz))
        if not (u and m):
            continue
        base = u["v8000"][2]
        check(near(u["bend_other"][2], base, 0.01),
              "%s ump: a per-note bend of key 70 leaves key 69 at %.1f Hz (%.1f)" % (tag, base, u["bend_other"][2]))
        want = 2 * base if kind == "pernote" else base
        check(near(u["bend_own"][2], want, 0.01),
              "%s ump: the per-note bend of key 69, +12 semitones, reads %.1f Hz, want %.1f (%s)" % (
                  tag, u["bend_own"][2], want, "TUNING of its note" if kind == "pernote" else "no MIDI 1.0 form"))
        check(near(u["chan_bend"][2], base * 2 ** (2 / 12), 0.015),
              "%s ump: the channel bend to the top reads %.1f Hz, +2 semitones of %.1f is %.1f" % (
                  tag, u["chan_bend"][2], base, base * 2 ** (2 / 12)))
        for win in ("v8000", "v81ff", "bend_other", "bend_own", "chan_bend"):
            if win == "bend_own" and kind == "pernote":
                check(near(m[win][2], base, 0.01),
                      "%s midi1: bend_own has no MIDI 1.0 form, key 69 stays at %.1f Hz (%.1f)" % (tag, base, m[win][2]))
                continue
            check(abs(u[win][1] - m[win][1]) <= 0.1 and near(u[win][2], m[win][2], 0.005),
                  "%s %s: ump reads what midi1 reads, %.2f dBFS %.1f Hz against %.2f dBFS %.1f Hz" % (
                      tag, win, u[win][1], u[win][2], m[win][1], m[win][2]))
    print("ump-instrument-check: %s" % ("all passed" if not fails else "%d failure(s)" % fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
