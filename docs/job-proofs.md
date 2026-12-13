# Job proofs — the round-trip ledger of plugin-hostd

Every operator job this daemon has one row here: PROVEN (tier 1) on the real substrate, or still OWED. The columns are the
openmixer ledger's own (`docs/design/job-proofs.md` there), so its job-proofs tool reads this file unchanged.
`tests/job_proofs.py` holds it (`make check-job-proofs`, part of `make test`): a tier-1 row cites `<file>:<test name>` that
exists and names the run that shows it, the owed set only shrinks, and a proven row cannot be deleted.

- **tier 1**: the job itself, measured on the real substrate (real workers, a real PipeWire graph, audio read back).
- **tier 2**: real code on a stand-in (a fake host, a recorder, a C oracle). Owed.
- **tier 3**: the model talking to itself. Owed.

| job | tier | proof | shadow probe | strongest evidence today |
|---|---|---|---|---|
| a Zynthian chain of omx-plugins members plays in its declared order and keeps playing when a member leaves or crashes | **1 — job proof EXISTS** | tools/zynthian/test-chain-round-trip.py:three_members_play_in_the_declared_order | measured only | `tools/zynthian/test-chain-round-trip.py:214`, driven by `chain-e2e.sh --round-trip`: the daemon and the real omx-clap-host workers in a private namespace, each member's audio measured member by member, with three sabotages red (reverse run, last member left out, chain not re-formed). Run: .github/workflows/ci.yml:985 chain-e2e.sh --round-trip. |
| one strip's worker is killed and the other strip's audio never changes | **1 — job proof EXISTS** | tests/jack_e2e.py:audio_of_the_other_strip_never_changes_when_one_worker_is_killed | measured only | `tests/jack_e2e.py:214`: two strips on a real JACK graph, one worker killed, the other's output compared with `tests/jack_levels`. Run: .github/workflows/ci.yml:198 make test-jack. |
| a Zynthian chain plays after plugin-hostd-start.sh | 2 — the start script is exercised on a device by `tools/zynthian/stress-pi5.py` (hand-run, not in CI); no test starts the daemon through the script and grades audio over the socket | — | measured only | OWED. First row of the quality-gates umbrella (plugin-hostd#472): a job test over the socket, graded by audio, after `plugin-hostd-start.sh`. `tools/zynthian/stress-pi5.sh` is the only caller today. |
| the files a pin holds are the ones plugin-qualify hashes | 2 — real daemon, fixture bundles, no plugin-qualify on the other end | — | measured only | OWED. `tests/pin_files_test.sh` (`make test-pin-files`) holds `--pin-files` on a fixture bundle; plugin-qualify's `hostd-pin-files.test.ts` holds its side on a fake list; no test drives both. |
