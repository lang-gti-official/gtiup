# Testing the GTI manager

Build the production target as `gtiup`. Build the isolated test CLI with `gti build gtiup-test --release --locked --offline` and pass its path to `python3 tests/test_critical.py --binary PATH`. Only the test build enables loopback fixture overrides.

## Two independent layers

- `helpers.gti` uses repeated `[[test("name", arguments...)]]` rows, ordinary
  `[[test]]` functions, and `std.testing` assertions through the manifest's
  `helper-tests` target. Its 23 independently reported cases exercise lower-risk
  whitespace handling, display labels, version notices, error presentation,
  temporary files, bounded subprocess capture, and scope cleanup.
  These tests are also a real consumer of GTI discovery, isolated child processes,
  parallel execution, filtering, deadlines and JSON reports.
- `test_critical.py` uses Python's `unittest`, `hashlib`, `tarfile`, subprocesses
  and a loopback HTTP fixture server to exercise the compiled **real CLI**.
  Python creates inputs and checks exit status, filesystem contents, permissions,
  hashes, settings and preservation of the previous installation. Neither the
  expected result nor its assertion is compiled by GTI. This reduces the risk
  of a shared compiler bug making both implementation and assertion agree on an
  incorrect result. It is still testing, not proof against every miscompilation.

Critical cases cover bootstrap/proxies, preserving unowned files, linked-prefix
containment and ownership, argument/exit-status forwarding, selection precedence,
install/update hashes and identities, hostile archives, failed downloads,
corrupt settings, garbage collection, concurrent settings writers, self-update
success and rollback at all three publication stages, bounded version probes,
and LSP compatibility/identity/downgrade checks and compiler preservation.

Every Python test has a private temporary HOME, GTIUP_HOME, working directory and
loopback server. The executable must be passed explicitly (never found through
PATH). Before a network-capable command the suite verifies that
`GTIUP_TEST_SERVER` rejects a non-loopback value. This fails closed if a build
without `GTIUP_TESTING` is supplied. No real releases or GitHub credentials are
needed. Synthetic compiler/LSP fixtures run under host Python; synthetic manager
update fixtures are shell scripts, not alternative builds of the GTI assertions.

Source toolchain tests use real Git, CMake and Ninja with a tiny local CMake
package. Git permits only the file transport during these cases, and the
abbreviated commit lookup uses the loopback server. The tests exercise
selection, updates, rollback, shared builds, deletion and garbage collection
without building the compiler or touching the user's toolchains.
