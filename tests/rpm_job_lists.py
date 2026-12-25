#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
"""rpm_job_lists.py [<root>] | --self-test: ci.yml's rpm job reads what packaging/plugin-hostd.spec declares.

The rpm job holds three hand-written lists beside the spec, and twice on 2026-12-17 the spec moved and none did, so devel
was red on every pull request until 2026-12-22 (the full preflights of 328037d3, 3898b58c, 820115aa and d100fab3):
- the file list of plugin-hostd-devel (`for rpm in rpms/plugin-hostd-devel-...; printf ... > expected.txt; diff`): 832bb1f6 added
  <plugin-hostd/pqdb.h> to the spec's %files devel, the list kept four files, and the diff was red;
- the file list of plugin-hostd-tests, the same shape: d3510009 shipped the store tests, their shims and the bench scenarios
  (fifteen files) and the list kept four; its diff hid behind the devel one, which the job met first;
- the rpms install-clean puts in the clean root: d3510009 made plugin-hostd-tests Require plugin-hostd-devel of the same build,
  the list named no devel rpm, and dnf answered "nothing provides plugin-hostd-devel = <version-release>".

Held here: each expected list IS the spec's %files of that subpackage (%license and %doc under the package's own directories,
%dir lines skipped as the job skips directories, the install macros expanded, a manual page's `*` read as the .gz rpmbuild
makes); and every subpackage the clean root installs
has each sibling it Requires at this build's exact version-release (`%{name}-<sub> = %{version}-%{release}`) in that same
rpms list. Each disagreement is named. --self-test plants a spec file each list lacks and a required sibling the rpms lack,
and must see every one.
"""
import os
import re
import sys

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] != "--self-test" else \
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = "packaging/plugin-hostd.spec"
CI = ".github/workflows/ci.yml"
NAME = "plugin-hostd"
MACROS = {"%{_includedir}": "/usr/include", "%{_datadir}": "/usr/share", "%{_libexecdir}": "/usr/libexec",
          "%{_bindir}": "/usr/bin", "%{_mandir}": "/usr/share/man", "%{_libdir}": "/usr/lib64"}


SUBS = ("devel", "jalv", "tests")  # the subpackages whose file list the rpm job diffs against a printf'd expected.txt


def spec_files(spec, sub):
    """the installed paths of the spec's %files <sub>: %license and %doc land under the package's own directories"""
    m = re.search(r"^%files " + sub + r"\n(.*?)(?=^%files|^%changelog|\Z)", spec, re.M | re.S)
    if not m:
        return None
    out = set()
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("%dir"):
            continue
        if line.startswith("%license "):
            out.add("/usr/share/licenses/%s-%s/%s" % (NAME, sub, line.split(None, 1)[1]))
        elif line.startswith("%doc "):
            out.add("/usr/share/doc/%s-%s/%s" % (NAME, sub, line.split(None, 1)[1]))
        else:
            for k, v in MACROS.items():
                line = line.replace(k, v)
            out.add(re.sub(r"^(/usr/share/man/man\d/.*\.\d)\*$", r"\1.gz", line))
    return out


def ci_expected(ci, sub):
    """the paths the rpm job's <sub> loop prints into expected.txt (the rpm glob ends in .noarch.rpm or .${{ matrix.arch }}.rpm)"""
    m = re.search(r"for rpm in rpms/" + NAME + "-" + sub + r"-\[0-9\]\*\.[^;\n]*\.rpm; do\n(.*?)diff -u expected\.txt files\.txt", ci, re.S)
    if not m:
        return None
    block = m.group(1)
    p = block.find("printf '%s\\n'")
    if p < 0:
        return None
    text = block[p:block.find("| sort > expected.txt")].replace("\\\n", " ")
    return {t for t in text.split() if t.startswith("/")}


def spec_sibling_requires(spec):
    """{subpackage: {sibling subpackage it Requires at this exact version-release}}; '' is the main package"""
    out = {}
    cur = ""
    for line in spec.splitlines():
        m = re.match(r"^%package(?:\s+-n\s+(\S+)|\s+(\S+))\s*$", line)
        if m:
            cur = m.group(2) if m.group(2) else m.group(1).replace(NAME + "-", "", 1)
            out.setdefault(cur, set())
            continue
        if re.match(r"^%(files|build|install|check|prep|changelog|description)\b", line):
            cur = None
            continue
        if cur is None:
            continue
        m = re.match(r"^Requires:\s+%\{name\}(?:-(\S+?))?(?:%\{\?_isa\})?\s*=\s*%\{version\}-%\{release\}\s*$", line)
        if m:
            out.setdefault(cur, set()).add(m.group(1) or "")
    return out


def ci_clean_root_rpms(ci):
    """the subpackages the rpm job's install-clean puts in the clean root ('' the main package), from its rpms: block"""
    m = re.search(r"install-clean@[^\n]*\n\s+with:\n\s+rpms: \|\n(.*?)\n\s+(?:packages|root):", ci, re.S)
    if not m:
        return None
    subs = set()
    for line in m.group(1).splitlines():
        line = line.strip()
        g = re.match(r"rpms/plugin-hostd(?:-([a-z][a-z-]*?))?-\[0-9\]", line)
        if g:
            subs.add(g.group(1) or "")
    return subs


def judge(spec, ci):
    """the reasons ci.yml's rpm job disagrees with the spec; [] when it reads what the spec declares"""
    why = []
    for sub in SUBS:
        files, expected = spec_files(spec, sub), ci_expected(ci, sub)
        if files is None:
            why.append("%s has no %%files %s" % (SPEC, sub))
        elif expected is None:
            why.append("%s's rpm job has no expected.txt loop for %s-%s" % (CI, NAME, sub))
        else:
            why += ["the spec's %%files %s installs %s and the rpm job's expected list does not name it" % (sub, f) for f in sorted(files - expected)]
            why += ["the rpm job's expected list names %s and the spec's %%files %s does not install it" % (f, sub) for f in sorted(expected - files)]
    reqs, installed = spec_sibling_requires(spec), ci_clean_root_rpms(ci)
    if installed is None:
        why.append("%s's rpm job has no install-clean rpms: block naming this build's rpms" % CI)
    else:
        for sub in sorted(installed):
            for need in sorted(reqs.get(sub, ())):
                if need not in installed:
                    why.append("the clean root installs %s-%s, which Requires %s-%s of the same build, and the rpms list has no %s-%s rpm"
                               % (NAME, sub or "(main)", NAME, need or "(main)", NAME, need or "(main)"))
    return why


def self_test():
    """a spec file the list lacks and a required sibling the rpms lack are each named; an agreeing pair is not"""
    spec = ("%package devel\nRequires: %{name}-contract = %{version}-%{release}\n%package tests\n"
            "Requires: %{name}%{?_isa} = %{version}-%{release}\nRequires: %{name}-devel = %{version}-%{release}\n"
            "%package jalv\nRequires: %{name} = %{version}-%{release}\n%package -n plugin-hostd-contract\n%files devel\n%license COPYING\n%doc README.md\n"
            "%{_includedir}/plugin-hostd/vocabulary.h\n%{_datadir}/pkgconfig/plugin-hostd.pc\n%files jalv\n"
            "%{_bindir}/plugin-hostd-jalv\n%{_mandir}/man1/plugin-hostd-jalv.1*\n%files tests\n%license COPYING\n"
            "%dir %{_libexecdir}/plugin-hostd/tests\n%{_libexecdir}/plugin-hostd/tests/fake-host\n%changelog\n")
    ci = ("          for rpm in rpms/plugin-hostd-devel-[0-9]*.noarch.rpm; do\n            rpm -qlp \"$rpm\"\n"
          "            printf '%s\\n' /usr/share/pkgconfig/plugin-hostd.pc \\\n              /usr/include/plugin-hostd/vocabulary.h \\\n"
          "              /usr/share/doc/plugin-hostd-devel/README.md /usr/share/licenses/plugin-hostd-devel/COPYING | sort > expected.txt\n"
          "            diff -u expected.txt files.txt\n          done\n"
          "          for rpm in rpms/plugin-hostd-jalv-[0-9]*.noarch.rpm; do\n            rpm -qlp \"$rpm\"\n"
          "            printf '%s\\n' /usr/bin/plugin-hostd-jalv /usr/share/man/man1/plugin-hostd-jalv.1.gz | sort > expected.txt\n"
          "            diff -u expected.txt files.txt\n          done\n"
          "          for rpm in rpms/plugin-hostd-tests-[0-9]*.${{ matrix.arch }}.rpm; do\n            rpm -qlp \"$rpm\"\n"
          "            printf '%s\\n' /usr/libexec/plugin-hostd/tests/fake-host \\\n"
          "              /usr/share/licenses/plugin-hostd-tests/COPYING | sort > expected.txt\n"
          "            diff -u expected.txt files.txt\n          done\n"
          "      - uses: Open-Mixer/.github/.github/actions/install-clean@openmixer-v1\n        with:\n          rpms: |\n"
          "            dep-rpms/plugin-db-devel-[0-9]*.${{ matrix.arch }}.rpm\n            rpms/plugin-hostd-[0-9]*.${{ matrix.arch }}.rpm\n"
          "            rpms/plugin-hostd-contract-[0-9]*.noarch.rpm\n            rpms/plugin-hostd-devel-[0-9]*.noarch.rpm\n"
          "            rpms/plugin-hostd-tests-[0-9]*.${{ matrix.arch }}.rpm\n          packages: python3\n")
    assert judge(spec, ci) == [], judge(spec, ci)
    planted = spec.replace("%{_includedir}/plugin-hostd/vocabulary.h\n", "%{_includedir}/plugin-hostd/vocabulary.h\n%{_includedir}/plugin-hostd/pqdb.h\n")
    why = judge(planted, ci)
    assert any("/usr/include/plugin-hostd/pqdb.h and the rpm job's expected list does not name it" in w for w in why), why
    planted = ci.replace("            rpms/plugin-hostd-devel-[0-9]*.noarch.rpm\n", "")
    why = judge(spec, planted)
    assert any("plugin-hostd-tests, which Requires plugin-hostd-devel" in w for w in why), why
    planted = ci.replace("/usr/include/plugin-hostd/vocabulary.h \\\n", "")
    why = judge(spec, planted)
    assert any("the spec's %files devel installs /usr/include/plugin-hostd/vocabulary.h" in w for w in why), why
    planted = spec.replace("%{_libexecdir}/plugin-hostd/tests/fake-host\n", "%{_libexecdir}/plugin-hostd/tests/fake-host\n%{_libexecdir}/plugin-hostd/tests/store_tests.py\n")
    why = judge(planted, ci)
    assert why == ["the spec's %files tests installs /usr/libexec/plugin-hostd/tests/store_tests.py and the rpm job's expected list does not name it"], why
    planted = ci.replace(" /usr/share/man/man1/plugin-hostd-jalv.1.gz", "")
    why = judge(spec, planted)
    assert why == ["the spec's %files jalv installs /usr/share/man/man1/plugin-hostd-jalv.1.gz and the rpm job's expected list does not name it"], why
    print("ok   rpm_job_lists: a spec file a list lacks (devel, jalv, tests), a list file the spec lacks and a required sibling the rpms lack are each named")


def main():
    """judge the tree, or run the self-test"""
    if "--self-test" in sys.argv[1:]:
        self_test()
        return
    spec = open(os.path.join(ROOT, SPEC), encoding="utf-8").read()
    ci = open(os.path.join(ROOT, CI), encoding="utf-8").read()
    why = judge(spec, ci)
    for w in why:
        print("FAIL " + w)
    if why:
        sys.exit("rpm_job_lists: %d disagreement(s) between %s and %s" % (len(why), CI, SPEC))
    print("ok   rpm_job_lists: the rpm job's devel, jalv and tests file lists and clean-root rpms are what the spec declares")


main()
