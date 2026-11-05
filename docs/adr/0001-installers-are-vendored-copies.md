# ADR-0001 — The installer plumbing block is a vendored copy, not a shared library

Date: 2026-11-03
Status: accepted

## Context

An architecture review of this repo found roughly 900 near-duplicate lines across the four
`install.py` files — the credential-resolution, HTTP-client, TLS, and small-utility block
(`load_dotenv`, `setting`, `choose_credential`, `build_ssl_context`, `ApiError`, `Api`, `identify`,
`sign_in`, plus `report`, `replace_imports`, `read_source`, `Ids`, and near-identical `upsert_*`
functions). The copies have already drifted:

- RESOLVED (wave 0): `open-webui-subagents/install.py:145` used to resolve an email from a
  lower-precedence source (`email = value or cli.get("email") or env.get("email") or
  dotenv.get("email")`) where `open-webui-inline-visualizer/install.py:139` omitted that line; a
  `--password` on the command line with an email in `.env` therefore worked in three installers
  and returned `None` in the visualizer. The line now exists in all four installers, and the
  credential-precedence tests catch precisely this drift.
- `ApiError` carries `status/method/path/detail` in the thinking-slider copy
  (`install.py:151-157`) and only `status/body` in the visualizer copy (`install.py:177-181`).
  Verified still true after wave 0.

The obvious fix is a shared module. Two conventions the root `AGENTS.md` pins rule it out:

1. **Every subproject is fully self-contained** — own `install.py`, `run_tests.sh`, `tests/`,
   `LICENSE`, `README.md`, `.env.example`, `docs/`. "Work scoped to one folder should not reach into
   the others."
2. **Installers use only the Python standard library**, so that nothing must be installed on the
   machine that installs. An installer is a file you copy to whatever machine has network access to
   the instance.

A shared module would delete about 900 lines and, with them, both conventions: installers would stop
being drop-in single files and start being a package that has to be present, on the path, in a
particular arrangement.

## Decision

**Keep the four copies. Declare them vendored. Make drift catchable per folder instead of invisible
across four.**

Concretely:

1. Each installer's header names the block as a vendored copy and the canonical source, so a fixer
   knows to port it rather than to patch one file. No runtime dependency is introduced.
2. Each folder gets an in-process adapter at the seam it already has. Every step function in the
   subagents, blackhole and thinking-slider installers already takes `api` as a parameter
   (`upsert_tool(api, …)`, `uninstall(api, …)`, `sync_controls(api, …)`), so the seam exists — the
   subagents and blackhole test suites used to bypass it by driving a real `ThreadingHTTPServer` in-process
   on a daemon thread (a threaded-socket harness: ~115 lines in blackhole, ~143 in subagents); wave 0 landed the
   in-process `FakeApi` for both. The thinking-slider suite
   (`tests/test_filter.py:337-387`) already uses an in-process `FakeApi` and is the model to follow.
3. A credential-precedence test in each folder's own suite, so the drift above fails a test in the
   folder that has it rather than waiting for someone to diff four files.

## Consequences

**Good.**

- Both conventions survive. An installer stays a single stdlib-only file you can copy anywhere.
- The duplication becomes *known* duplication. Today it is only invisible duplication.
- Drift detection moves from a human diffing four files to each folder's own suite.

**Costs, accepted.**

- A genuine bug in precedence, TLS, or error messaging still has to be fixed four times. This ADR
  does not remove that cost; it makes the cost visible and names the canonical copy so the port is
  deliberate.
- Four suites can still disagree about behaviour even when each is green, because no test compares
  them. If that starts to bite, the escalation path is a root-level drift test that asserts the four
  copies are textually equivalent in the block — still no runtime dependency. That is a later
  decision, not this one.

## What this does not forbid

Deepening any installer's *internal* structure, and moving an installer's tests to an in-process
adapter, are both encouraged. This ADR is about the cross-folder dependency, not about the shape of
one folder.

## Reopen this ADR when

- A fifth installer makes the block four-to-five copies and the port cost dominates.
- Open WebUI gains a first-party installer mechanism that removes the copy-a-single-file constraint.
- A drift test proves too slow or too brittle to maintain.
