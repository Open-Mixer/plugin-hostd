How to contribute
=================

plugin-hostd is developed in the open at [Open-Mixer/plugin-hostd](https://github.com/Open-Mixer/plugin-hostd).

- **Report a problem** as an [issue](https://github.com/Open-Mixer/plugin-hostd/issues): what you ran, what you
  expected, what came back (the reply line or the event), and the versions of plugin-hostd and of the worker.
- **Change something** with a pull request against `main`. [BUILDING.md](../BUILDING.md) says how to build and which
  tests to run; every pull request runs the tests that need no audio server, builds the packages and installs them
  in a clean container. A fix comes with the test that fails without it.
- **Contracts**: `make contract-ratchet` (omx-contract's `omx-contract-ratchet`, described in its
  `docs/contract-ratchet.md`) holds every function a change touches, in C and Python and internal ones too, to a doc
  comment or docstring with `PRE:` and `POST:` lines, both checked (`OMXC_PRE` and `OMXC_POST` of
  `<omx-contract/check.h>`; `OMXC_RT_PRE` and `OMXC_RT_POST` on the audio thread, compiled out under `NDEBUG`), and every
  struct that keeps state to an `@invariant` line that a function checks. Old code gets its contract when it is next
  touched.
- **Documentation** is the markdown under `docs/`, published at openmixer.org/projects/plugin-hostd: a page there is
  listed in that site's own repository, openmixer-www.

The code is GPL-3.0-or-later ([COPYING](../COPYING)).
