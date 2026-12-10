How to contribute
=================

plugin-hostd is developed in the open at [Open-Mixer/plugin-hostd](https://github.com/Open-Mixer/plugin-hostd).

- **Report a problem** as an [issue](https://github.com/Open-Mixer/plugin-hostd/issues): what you ran, what you
  expected, what came back (the reply line or the event), and the versions of plugin-hostd and of the worker.
- **Change something** with a pull request against `main`. [BUILDING.md](../BUILDING.md) says how to build and which
  tests to run; every pull request runs the tests that need no audio server, builds the packages and installs them
  in a clean container. A fix comes with the test that fails without it.
- **Contracts**: `make contract-ratchet` (omx-contract's `omx-contract-ratchet`, described in its
  `docs/contract-ratchet.md`) holds every exported C function a change touches to a doc comment with `PRE:` and `POST:`
  lines and its PRE checked (an `assert`, or `OMXC_PRE` of `<omxcontract/omx_check.h>`; `OMXC_RT_PRE` on the audio
  thread, compiled out under `NDEBUG`), and every touched public Python function to a docstring with both lines. Old
  code gets its contract when it is next touched.
- **Documentation** is the markdown under `docs/`, published at openmixer.org/projects/plugin-hostd: a page there is
  listed in that site's own repository, openmixer-www.

The code is GPL-3.0-or-later ([COPYING](../COPYING)).
