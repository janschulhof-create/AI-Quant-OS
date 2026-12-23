# Kernel-level isolation of AI-written strategy code, 2026-12-23

Under Docker's default profile the sandbox cannot create a network namespace (`unshare` is refused; seen on the owner's
laptop). Only a Python audit hook then stood between AI-written code and the network, the files and the environment of
the orchestrator, which runs under the same user and holds the Claude API key.

## What changed
- **Kernel filter (seccomp).** Strategy code, module level included, runs only in processes that first install an
  allow-list filter they cannot remove. They can compute, manage memory, read the clock and write one reply. The kernel
  refuses everything else, for native code too: opening files, sockets, new processes or threads, signals, reading
  other processes, new executable memory. No privileges, image change or Docker setting is needed.
- **Mandatory.** Each worker checks that the kernel enforces the filter before it loads strategy code. If not, nothing
  runs (`SandboxUnavailable`), and the AI development task waits before it makes a paid call. x86_64 and aarch64 are
  supported; aarch64 was checked against the kernel's syscall table only, not run.
- **One supervisor per request.** Strategy code no longer inherits memory of the process that handled earlier requests.
- **Replies are untrusted.** One line, bounded size, exact shape, values in [0, 1]; otherwise the request fails.
- **`aiq sandbox-check`** verifies a host; the CI `docker` job runs it in the hardened compose container.

Why not Landlock: it restricts paths, but strategy code needs no path at all, and Landlock depends on the kernel build.

## Evidence
- `tests/security/test_sandbox_kernel_filter.py` (27 tests, hand-written fixtures, SYNTHETIC data). Eleven attacks run
  with the static check and the audit hook out of the way: all are refused with the filter, and all succeed without it
  (control), including reading a fake secret from the parent's environment.
- First version (`837deb1`): sandbox tests passed in a Docker container with the compose restrictions (`cap_drop: ALL`,
  `no-new-privileges`, read-only root, uid 10001), where `network_namespace` is false and `seccomp` is true.
- The syscall numbers match the tables of Linux 6.6.
- The filter program is interpreted in a test: exactly the reviewed calls pass; x32, i386 and executable memory do not.
- Reviewer's measurement on the first version, 3,000 rows: 14.3 ms per request (before: 14.2 ms). Worker start 0.8 s
  (before: 0.2 s), because modules pandas would import later are now loaded up front.

## Independent review
A separate read-only reviewer examined the first version by functional tests, mutation tests and code reading. It did
not run native exploits, so this is not a penetration test.

| Severity | Finding | Status |
|---|---|---|
| Potentially high (code reading) | Strategy processes were forked from a process that had handled earlier requests, so remnants of later prices could be readable | Fixed by the supervisor. A memory scan is now a test; it found no remnant in the first version either |
| Medium | Code that parses but does not compile was reported as a broken host and never went back to the AI | Fixed, tested |
| Medium (code reading) | Module-level code could claim that the host was broken | Fixed, tested |
| Low / medium | Tests missed several ways to weaken the filter | Fixed: exact allow-list, file descriptors, executable memory |
| Low | Error text from the strategy process had no length limit on the host | Fixed, tested |

The same reviewer then checked the fixes (`aeb1b4c`): all five closed, no critical, high or medium defects. Two new low
ones are fixed with a test: nothing guarded the one-supervisor-per-request design, and closing an idle worker left a
zombie process where PID 1 does not reap. Request time after the redesign: 17.9 ms (one sample).

## Limits
- A hostile strategy could still pass a few bits between requests through its run time, because it can read the clock.
  AI code stays at most VALIDATED either way.
- A kernel vulnerability reachable through the allowed calls is out of scope.
- The CPU budget is checked between requests; one request may exceed it by at most the request timeout.
- Features that read files at run time (for example named time zones) stay unavailable to strategies, as before.
