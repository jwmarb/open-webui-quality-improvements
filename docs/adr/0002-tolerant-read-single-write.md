# ADR-0002 — Persisted state is read tolerantly and written in one format

Date: 2026-11-03
Status: accepted

## Context

Two extensions keep state that outlives any single deploy:

- **Subagents** writes run records into `chat.meta.subagent_runs` — inside Open WebUI's chat blobs,
  in a database this repo does not own and cannot migrate on demand. A plain-string index entry
  still loads today (`tool.py:425-447`), because an older format is still in the wild.
- **Blackhole** writes its ledger into tables in Open WebUI's database
  (`blackhole_ledger_entry`, `blackhole_state`, `blackhole_config`), which survive restarts and
  image upgrades. Column migration is already handled per adapter, with deliberately different
  failure modes: `SQLiteLedgerStore._migrate_columns` (`ledger.py:248-266`) re-raises, while the Open
  WebUI store's version (`ledger.py:576-612`) logs and never raises.

Several planned deepenings change the interfaces in front of this state — the run registry, the
`LedgerStore` split, the child-session module. Each of them faces the same question: may the deepened
module assume one stored shape, or must it keep reading whatever is already there?

The alternative — a forward migration on install, then clean interfaces — is attractive and wrong
here, for three reasons:

1. **A migration is new failure surface on someone else's live database.** This repo's installers
   talk to a running instance over HTTP with no lock on the rows they touch.
2. **A partial or rolled-back deploy becomes unreadable.** Every installer is idempotent and
   re-runnable precisely because nothing it does is one-way. A migrated row that a rollback leaves
   behind, read by code that assumes the old shape (or vice versa), is worse than either shape.
3. **Half-finished rollouts are normal here.** Runs are in flight across a plugin reload — that is
   the entire reason `_runtime()` adopts state by reference (`tool.py:2456-2537`). Code that cannot
   read what a still-running older generation wrote is not safe to deploy.

## Decision

**Every deepened module reads tolerantly and writes in exactly one format.**

- The interface may be small and typed; the *reader* accepts every shape previously written, and the
  *writer* emits only the current one.
- Tolerance lives **inside** the module, behind its interface. It is never part of the interface, and
  never pushed out to callers. This is the price of the deep shape, and it is paid once per module
  rather than once per caller.
- No install-time data migration. Schema creation stays idempotent (`CREATE TABLE IF NOT EXISTS`,
  add-missing-column), as it already is.
- Legacy readers are deleted only when there is evidence no such row survives — and that evidence is
  a count against a live database, not a date in a changelog.

## Consequences

**Good.**

- Any deploy is safe at any point: forward, rolled back, or half-applied.
- Deepened interfaces stay small. The tolerance is an implementation detail, which is exactly what
  depth buys — a caller of the run registry never learns that a plain-string entry once existed.
- Nothing in this repo becomes one-way, which preserves the idempotent-install convention.

**Costs, accepted.**

- Permanent tolerance code. Some of it will outlive every row it tolerates.
- A module's reader is wider than its writer, so "what shapes exist" is answerable only by reading
  the module. Mitigation: each reader branch carries a comment naming the shape it accepts and why.

## Reopen this ADR when

- This repo gains ownership of the host database — a migration step run by the extension itself, in
  the server process, transactionally, with a rollback path.
- A stored shape is proven to have zero surviving rows somewhere, and the tolerance for it is
  costing more than the branch is worth. Delete that one reader; keep the rule.
