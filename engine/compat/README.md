# Android legacy login compatibility engine

This release distributes a **modified**, not official, Tailscale engine:
`1.106.5-kst2`. Numeric state/update ordering uses `1.106.5`.
See `source.json` for the pinned upstream commit, source checksum and Go version.
The upstream BSD license is shipped at `tailscale/Tailscale-LICENSE.txt`.

## Changes

- Retry route-netlink initialization without strict checking only when the
  kernel returns ENOPROTOOPT/EOPNOTSUPP. Do not bypass permission failures.
- Feed the already-selected Android dnsproxyd resolver to dnscache's forwarder,
  which the control client copies; do not change resolvers on non-Android hosts.
- Return an explicit outbound-interface discovery error instead of silently
  binding control sockets to loopback. Never fall back to unbound sockets.
- In native mode only, resolve accepted subnet overlaps inside the engine's
  OS route configuration. No extra policy rules, packet filters or routing
  tables are installed. Default routes, host routes, WireGuard peer selection
  and strict exit-node behavior stay with the upstream engine.

## LAN evidence and limits

`local-lan.patch` connects the Linux helpers to upstream network and peer
updates. A candidate must have an up, running numbered `wlan`, `swlan` or
`eth` interface, a matching kernel-connected main route and a gateway on
that link (including Android per-network tables). Public, CGNAT, Tailscale,
downstream-only, ambiguous and overly broad networks are excluded. Eligible
IPv4 masks are /16 or narrower; IPv6 ULAs require /64 or narrower.

Auto additionally requires one approved primary advertiser with a unique
node/discovery key, an exact on-link prefix and a published on-link endpoint.
It sends a fresh encrypted discovery Ping bound to that interface and local
address, with one hop, and requires the expected peer, transaction and exact
reflected source address and port. No DERP or relay fallback is attempted.
Only the matching subnet is removed from the OS tunnel routes on success;
no generic inbound-traffic bypass is installed. With no proof, including
after a failed check, normal Tailscale routing remains in effect.

Proofs are in memory only. Link changes invalidate them. Checks retry after
three seconds for the first two failures, then every 30 seconds while a
candidate exists. If the OS reports no change on a same-address roam,
the last decision can persist until revalidation. This is a routing hint,
not authentication of the whole LAN or protection against active relaying.

## Rebuild

On Linux/WSL, obtain the source archive listed in `source.json` and Go 1.27.5.
Use a staging output directory. Do not commit the generated executables:

```sh
GO=/path/to/go bash scripts/build-compat-engine.sh tailscale-v1.106.5.tar.gz ./engine-output
```

The script verifies source SHA256 and toolchain version, applies the patch
without fuzzy matching, builds CGO-disabled Linux ARMv7/ARM64 binaries, stamps
the modified version, and emits the upstream license. Dependencies are verified
using upstream go.sum and Go's checksum database (do not set GOSUMDB=off).

The module builder uses this script for missing engine files. For a future
engine, update the pins, builder, `files/VERSION.txt`, individual payload
hashes in `files/manifest.sha256` and source provenance together. Only HEV
helpers are obtained from a pinned, previously released archive.

## Engine update policy

`tailscale/engine-policy` pins this release to its bundled compatibility engine.
An external official engine of the same/older numeric version is retained on
disk but not selected. A newer external engine is rejected before stopping the
current service rather than silently downgraded. Official engine check remains
read-only; download/apply is disabled until a module release changes the policy.
Install the ZIP normally through the module manager; no manual pointer edits.

## Reproduction

`tests/compat/issue1/verify-pair.sh` builds the pristine and patched upstream code
and checks both negative and positive results. Requires x86_64 Linux, gcc,
Python, iproute2, util-linux, user/network/mount namespaces, and the pinned Go.

```sh
GO=/path/to/go bash tests/compat/issue1/verify-pair.sh tailscale-v1.106.5.tar.gz ./evidence
```

This uses real upstream code, a private Android dnsproxyd wire-protocol fixture,
empty resolver configuration, a policy-table-only default route, and a seccomp
filter that rejects the strict-check socket option. It also tests supported
strict checking, EPERM, EOPNOTSUPP, changed interface, no route and recovery.
It also runs the LAN policy tests and an encrypted discovery exchange with
an upstream receiver in a second isolated network namespace. Both sides use
temporary keys. Host network routes and DNS are untouched.

For full native-daemon validation, build upstream cmd/tailscale and
cmd/tailscaled from the patched tree, copy `tests/compat/issue1/control.go` into
a temporary `cmd/kst-control/main.go` there and build it. Run
`daemon-isolated.sh DAEMON CLI TESTCONTROL SECCOMP OUTPUT_DIRECTORY` alongside
`dnsproxyd.py`. It asserts a new auth URL, completes local test authorization,
and checks BackendState=Running plus the native TUN. It also puts a fixture
in the daemon-created private inbox and checks `tailscale file get` against
it. This verifies pickup, not peer-to-peer transfer. It uses a private mock
control/DERP/STUN server, not a production account.

Set `KST_TEST_LAN=1 KST_TEST_LAN_EXIT=1` for the overlapping subnet scenario.
The advertised endpoint is a regular host on the LAN, separate from the
gateway. The harness swaps the responder's key at the same IP, checks
the actual routes under both exit policies, then removes the Wi-Fi link.
Set `KST_TEST_LAN_MODE=local` or `tailscale` for the two manual choices.
Use a native Linux build to exercise policy routing. User-mode emulators
can lack netlink support for listing policy rules.

These tests do not emulate the reporter's entire Android ROM, SELinux policy,
vendor kernel or SukiSU implementation.
