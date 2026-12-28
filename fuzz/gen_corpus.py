#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# The seed corpus of the two fuzz harnesses (make fuzz-corpus), written from what is declared: plugin-hostd-protocol's
# JSON of the protocol and of mod-host's (PROTOCOL_JSON and MODHOST_JSON, which the Makefile takes from pkg-config, or
# tests/declared.py's lookup) for the command harness, every verb with sample arguments, and
# the send lines of docs/guide.md and docs/own-host.md; and, for the reply harness, worker feedback cut every way the
# reader has a branch for. Nothing is fetched and nothing is random: the same tree writes the same files.
#
# Usage: gen_corpus.py <dir>   (writes <dir>/command/ and <dir>/reply/)
import json, os, re, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import declared  # noqa: E402

# ---------------------------------------------------------------- the command harness: [flags] [u16 LE len] [bytes]

SAMPLE = {
    "uri": "urn:fuzz:plugin", "instance": "0", "chain": "1", "name": "p", "max_instances": "4", "format": "clap",
    "cpu-list": "0-1", "nice": "-", "path": "lib/fuzz.so", "sha256": "0" * 64, "scheme": "omx-layout/1",
    "verdict": "isolated", "worker": "w1", "page": "0", "symbol": "gain", "index": "0", "channel": "0", "key": "60",
    "velocity": "100", "#RRGGBB": "#336699", "client_name": "fuzz_client",
    # the placement verbs: a rack that is a number and a mode, so that rack_set, rack_get, place and the placed add reach
    # the supervisor instead of the number refusal
    "rack": "1", "mode": "own",
}
MOD_HOST_SAMPLE = {"%i": "0", "%s": "x", "%f": "0.5"}


def items(syntax):
    """the items of a declared syntax: runs with no space outside <...> and [...]"""
    out, cur, depth = [], "", 0
    for c in syntax:
        if c == " " and depth == 0:
            if cur:
                out.append(cur)
            cur = ""
            continue
        if c in "<[":
            depth += 1
        elif c in ">]" and depth:
            depth -= 1
        cur += c
    if cur:
        out.append(cur)
    return out


def placeholder(m):
    """a sample for <name>; of <a | b> the sample for a, or a itself when it is a word of the protocol"""
    alternatives = [a.strip() for a in m.group(1).split("|")]
    if alternatives[0] in SAMPLE:
        return SAMPLE[alternatives[0]]
    return alternatives[0] if len(alternatives) > 1 else "x"


def word(item, full):
    """one sample word for an item of a syntax"""
    item = re.sub(r"\[([^\[\]]*)\]", (lambda m: m.group(1).replace("...", "")) if full else "", item)
    return re.sub(r"<([^<>]*)>", placeholder, item)


def sample(syntax, full):
    """sample arguments for a declared syntax: every required word, and with `full` every optional one"""
    words, its = [], items(syntax)
    i = 0
    while i < len(its):
        it = its[i]
        i += 1
        if it == "|":
            i += 1
            continue
        if it.startswith("[") and it.endswith("]"):
            # the group whole, as its own syntax: "[to <rack>]" is two words, "[ask | no-ask]" its first alternative
            if full:
                words.extend(sample(it[1:-1], full))
            continue
        words.append(word(it, full))
    return words


def message(text, flags=0):
    b = text.encode() if isinstance(text, str) else text
    return bytes([flags]) + len(b).to_bytes(2, "little") + b


def command_corpus(out):
    seeds = {}
    phd = json.load(open(os.environ.get("PROTOCOL_JSON") or declared.variable("protocoljson")))
    mod = json.load(open(os.environ.get("MODHOST_JSON") or declared.variable("modhostjson")))
    lines = []
    for v in phd["verbs"] + phd["instance_verbs"]:
        lines.append(("plugin-hostd-" + v["name"], [v["name"]] + sample(v["arguments"], False),
                      [v["name"]] + sample(v["arguments"], True)))
    for c in mod["commands"]:
        args = [MOD_HOST_SAMPLE.get(a, "x") for a in c["args"]]
        lines.append(("mod-host-" + c["verb"], [c["verb"]] + args, [c["verb"]] + args + (["tail"] if c["optional_tail"] else [])))
    for name, short, full in lines:
        seeds[name] = message(" ".join(short))
        if full != short:
            seeds[name + "-full"] = message(" ".join(full))
        # one word too many, the supervisor refusing, and the words split by tabs
        seeds[name + "-extra"] = message(" ".join(full + ["extra"]))
        seeds[name + "-refused"] = message(" ".join(short), flags=1 | (2 << 1))
        seeds[name + "-tabs"] = message("\t".join(short) + "\r\n")
    # the placements of add, one by one
    for p in ("own", "default", "pool:p", "pool:p fuzz_client", "fuzz_client", "own fuzz_client extra"):
        seeds["add-" + re.sub(r"[^a-z_]", "-", p)] = message("add urn:fuzz:plugin 0 " + p)
    seeds["add-instance-past-the-table"] = message("add urn:fuzz:plugin 10000")
    # the one add of the ruling of 2026-11-30: to <rack>, place=<mode>, each optional, then the client and the ask word;
    # a line that mixes them with an old placement word, or has one word more, is refused; a bare `to` is a client name
    for name, p in (("add-to-rack", "to 1"), ("add-to-rack-place-client", "to 1 place=own fuzz_client"),
                    ("add-to-rack-place-client-extra", "to 1 place=own fuzz_client extra"),
                    ("add-to-rack-old-placement", "to 1 own"), ("add-place-ask", "place=chain ask"),
                    ("add-place-empty", "place="), ("add-place-not-a-mode", "place=x"),
                    ("add-to-not-a-number", "to x"), ("add-to-bare", "to"), ("add-to-rack-ask", "to 1 ask"),
                    ("add-place-pool-client-no-ask", "place=pool:p fuzz_client no-ask")):
        seeds[name] = message("add urn:fuzz:plugin 0 " + p)
    # a segment of a rack whose members have ports of their own, in an add and in a place, and the rack_set that gives them
    seeds["add-to-segment"] = message("add urn:fuzz:plugin 0 to 1.2 place=chain fuzz_client")
    seeds["add-to-segment-not-a-number"] = message("add urn:fuzz:plugin 0 to 1.x")
    seeds["place-to-segment"] = message("place 1 auto to 1.2")
    seeds["place-to-another-word"] = message("place 1 auto at 1")
    seeds["rack-set-ports"] = message("rack_set 1 ports=member client=fuzz_rack")
    seeds["rack-set-ports-of-another-kind"] = message("rack_set 1 ports=chain client=fuzz_rack")
    # rack_set with a mode that has no placement= key is refused with no call
    seeds["plugin-hostd-rack_set-bare-mode"] = message("rack_set 1 own")
    seeds["remove-all"] = message("remove -1")
    seeds["chain-of-many"] = message("chain 1 " + " ".join(str(i) for i in range(70)))
    seeds["chain-not-a-number"] = message("chain 1 0 x")
    seeds["chain-id-not-a-number"] = message("chain x 0")
    seeds["add-too-few"] = message("add urn:fuzz:plugin")
    # a CLAP file whose name holds a space, written bare: the uri goes on to the word that holds its '#'
    seeds["add-clap-path-with-a-space"] = message("add clap:/usr/lib/clap/Surge XT.clap#org.surge 0 own fuzz_client")
    seeds["pin-set-long"] = message("pin_set urn:fuzz:plugin lib/fuzz.so=%s %s:%s%s" %
                                    ("0" * 64, "omx-layout/1", "0" * 64, " " * 4100))
    seeds["pin-set-layout-unknown"] = message("pin_set urn:fuzz:plugin lib/fuzz.so=%s -" % ("0" * 64))
    seeds["pin-set-bad-verdict-key"] = message("pin_set urn:fuzz:plugin lib/fuzz.so=%s omx-layout/1:%s isolated" %
                                               ("0" * 64, "0" * 64))
    seeds["pin-clear-refused"] = message("pin_clear all", flags=1)
    seeds["empty"] = message("")
    seeds["only-spaces"] = message("  \r\n")
    seeds["nul-inside"] = message(b"remove 0\0remove 1")
    seeds["trailing-cr-tab"] = message("param_set 0 gain 6\r\t")
    seeds["leading-space"] = message("  param_set 0 gain 6")
    seeds["many-words"] = message("param_set 0 " + " ".join("w%d" % i for i in range(80)))
    seeds["quit-refused-then-quit"] = message("quit now") + message("quit")
    # a command the daemon acts on whose line is not its words joined by one space, with no supervisor call
    seeds["quit-leading-space"] = message("  quit")
    # a word that starts with quit and is not quit: the daemon must not quit on it (the harness reads quit itself)
    seeds["quit-prefix"] = message("quitx")
    # one quoted word that starts with quit and holds a space: a word, not the verb quit (found by fuzz-run)
    seeds["quit-quoted-with-a-space"] = message('"quit now"')
    # a first word that starts with "@", in a session not granted tags: a tag and a command, a tag alone, "@" alone,
    # and one that is no tag; each is answered `not found` (the protocol page, Request tags)
    seeds["tagged-command"] = message("@a7 param_get 0 gain")
    seeds["tagged-nothing-after"] = message("@a7")
    seeds["tagged-at-alone"] = message("@ quit")
    seeds["tagged-no-tag"] = message("@!x remove -1")
    # a plugin name in quotes: with a space in its path, without one, an unterminated quote, a word with a quote inside
    seeds["quoted-add-space"] = message('add "clap:/p/My Plugins/x.clap#id" 0')
    seeds["quoted-add-plain"] = message('add "urn:fuzz:plugin" 0 own')
    seeds["quoted-pin-set"] = message('pin_set "clap:/p/My Plugins/x.clap#id" "lib dir/x.so"=%s omx-layout/1:%s' % ("0" * 64, "0" * 64))
    seeds["quoted-unterminated"] = message('add "urn:fuzz:plugin 0')
    seeds["quoted-then-text"] = message('add "urn:fuzz:plugin"x 0')
    seeds["quoted-tab"] = message('add\t"urn:fuzz:a\tb"\t0')
    # the escapes inside quotes: a backslash before the closing quote, then a tab inside the next word's quotes, which a reader
    # that misses the escape takes for a blank between words (found by fuzz-run), and a quote and a backslash in one word,
    # which the round trip writes again
    seeds["quoted-backslash-last-then-a-quoted-tab"] = message('policy_set "a\\\\" "b\tc"')
    seeds["quoted-quote-and-backslash"] = message('policy_set "a \\"b\\\\" "c\\\\d e"')
    # a quote opened at the end of the verb: the verb is the word without it (found by fuzz-run)
    seeds["quoted-nothing-after-the-verb"] = message('param_info"')
    # hello: the extensions asked for, none, a bad version, no version, and a session opened and then a tagged line
    seeds["hello-tags"] = message("hello 1 tags errors seq")
    seeds["hello-bare"] = message("hello 1")
    seeds["hello-bad-version"] = message("hello 0 tags")
    seeds["hello-no-version"] = message("hello")
    seeds["hello-then-tagged"] = message("hello 1 tags errors") + message("@a7 param_get 0 gain") + message("param_get 9 gain")
    # the input fuzz_command found first: flags and a length of "@", then a word of 31 "@" that a NUL ends
    seeds["tagged-found-by-fuzzing"] = b"@" * 34 + b"\0\x0b\0c\x19\0hain\x04\0 1 0 x"
    # the send lines of the guide and of the own-host page, each alone and as one session
    for doc, tag in ((os.path.join("docs", "guide.md"), "readme"), (os.path.join("docs", "own-host.md"), "own-host")):
        sends = re.findall(r'^\s*send "([^"]*)"', open(os.path.join(ROOT, doc)).read(), re.M)
        for n, line in enumerate(sends):
            seeds["%s-%d" % (tag, n + 1)] = message(line)
        seeds[tag + "-session"] = b"".join(message(line) for line in sends)
    write(out, seeds)


# ---------------------------------------------------------------- the reply harness: operations, fuzz/fuzz_reply.c

def line_limit():
    src = open(os.path.join(HERE, "fuzz_reply.c")).read()
    return int(re.search(r"^#define LINE_LIMIT (\d+)$", src, re.M).group(1))


def add():
    return b"\x00"


def write_(s, data):
    return b"\x01" + bytes([s]) + len(data).to_bytes(2, "little") + data


def drain(s):
    return b"\x02" + bytes([s])


def closed(s):
    return b"\x03" + bytes([s])


def remove(s):
    return b"\x04" + bytes([s])


def gone(i):
    return b"\x05" + bytes([i])


def eintr(s):
    return b"\x06" + bytes([s])


def event(text):
    return b"\x07" + len(text).to_bytes(2, "little") + text


def short_sends(k):
    return b"\x08" + bytes([k])


def controller_gone(closes):
    return b"\x09" + bytes([1 if closes else 0])


def controller_slow():
    """The controller reads slowly from here on, or, when it did, as before."""
    return b"\x09\x02"


def reply_corpus(out):
    limit = line_limit()
    feedback = b"param_set 0 gain 0.5000\0output_set 0 out 0.2500\0data_finish\0"
    begin = b"param_gesture 1 gain begin\0"
    seeds = {
        "lines": write_(0, feedback) + drain(0),
        "split-at-every-byte": b"".join(write_(0, feedback[i:i + 1]) for i in range(len(feedback))) + drain(0),
        "split-before-every-nul": b"".join(write_(0, part + b"\0") for part in feedback.split(b"\0")[:-1]) + drain(0),
        "truncated-tail": write_(0, feedback + b"param_set 0 ga") + drain(0) + closed(0) + drain(0) + remove(0),
        "interrupted": eintr(0) + write_(0, feedback) + drain(0),
        "gesture-held-then-removed": write_(0, begin) + drain(0) + remove(0),
        "gesture-ended-by-its-worker": write_(0, begin + b"param_gesture 1 gain end\0") + drain(0) + remove(0),
        "gesture-begun-twice": write_(0, begin + begin) + drain(0) + remove(0),
        "gesture-not-a-gesture": write_(0, b"param_gesture begin\0param_gesture_x 1 a begin\0param_gesture 1 a b\0") +
        drain(0) + remove(0),
        "gesture-of-a-removed-instance": add() + write_(0, begin + b"param_gesture 2 gain begin\0") + drain(0) +
        write_(1, b"param_gesture 1 freq begin\0") + drain(1) + gone(1) + remove(0),
        "gesture-held-at-the-end": write_(0, begin) + drain(0),
        "gesture-long": write_(0, b"param_gesture 1 " + b"s" * 2000 + b" begin\0") + drain(0) + remove(0),
        "line-at-the-limit": write_(0, b"x" * limit + b"\0") + drain(0),
        "line-past-the-limit": write_(0, b"x" * (limit + 1) + b"\0" + feedback) + drain(0),
        "line-past-the-limit-in-parts": write_(0, b"x" * (limit + 1000)) + drain(0) + write_(0, b"y" * 10 + b"\0") +
        write_(0, feedback) + drain(0),
        "buffer-grows": write_(0, b"x" * 5000) + drain(0) + write_(0, b"x" * 500 + b"\0" + feedback) + drain(0),
        "worker-closed": write_(0, feedback) + closed(0) + drain(0) + remove(0),
        "two-workers-interleaved": add() + write_(0, feedback[:10]) + write_(1, feedback) + drain(1) +
        write_(0, feedback[10:]) + drain(0) + remove(1) + remove(0),
        "workers-past-the-table": add() * 6 + write_(3, feedback) + drain(3),
        "event": event(b"worker_died w1 1234 signal:9 0"),
        "event-cut-at-nul": event(b"instance_restored 0 w1\0junk"),
        "controller-takes-a-few-bytes-a-send": short_sends(3) + write_(0, feedback + begin) + drain(0) + remove(0),
        "controller-closes": write_(0, begin) + drain(0) + controller_gone(True) + write_(0, feedback) + drain(0) +
        event(b"worker_died w1 1 exit:0 0") + remove(0),
        "controller-connection-reset": controller_gone(False) + write_(0, feedback + begin) + drain(0) + gone(1),
        # its socket takes nothing for a while: the lines wait in the relay, the daemon's own and those of two workers
        "controller-reads-slowly": controller_slow() + add() + event(b"worker_died w9 1234 signal:9 0") +
        write_(0, feedback) + drain(0) + write_(1, begin) + drain(1) + gone(1) + controller_slow() + write_(0, feedback) +
        drain(0),
        # more than the relay's ring holds, so the lines that wait go round its end
        "controller-reads-slowly-round-the-ring": controller_slow() +
        b"".join(write_(0, b"%d " % i + bytes([97 + i]) * 5000 + b"\0" + feedback) + drain(0) for i in range(5)),
        "controller-closes-with-lines-waiting": controller_slow() + write_(0, feedback + begin) + drain(0) +
        controller_gone(True) + write_(0, feedback) + drain(0) + remove(0),
        "controller-connection-reset-with-lines-waiting": controller_slow() + write_(0, feedback + begin) + drain(0) +
        controller_gone(False) + write_(0, feedback) + drain(0) + remove(0),
        # a line written, then its source removed or an instance gone with no read between the two
        "written-then-removed": write_(0, b"line1\0") + remove(0),
        "written-then-instance-gone": write_(0, b"line1\0") + gone(0),
        # the reports kept of an instance, a value its plugin moved and a register it changed, end with it
        "reports-of-a-removed-instance": write_(0, b"param_set 1 gain 0.5000\0abi_clobber 1 rbx\0"
                                                b"param_set 2 gain 0.5000\0abi_clobber 2 rbx\0") + drain(0) + gone(1),
    }
    write(out, seeds)


def write(out, seeds):
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    for name, data in sorted(seeds.items()):
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: gen_corpus.py <dir>")
    command_corpus(os.path.join(sys.argv[1], "command"))
    reply_corpus(os.path.join(sys.argv[1], "reply"))


main()
