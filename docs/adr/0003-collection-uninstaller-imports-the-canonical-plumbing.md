# ADR-0003 — The collection uninstaller imports the canonical installer plumbing

Date: 2026-11-19
Status: accepted

## Context

ADR-0001 kept the four installers' credential-resolution, HTTP-client, TLS and small-utility
block as **four deliberate copies**, with `open-webui-subagents/install.py` named as the
canonical copy. It also recorded when to reopen it: *"A fifth installer makes the block
four-to-five copies and the port cost dominates."*

The uninstaller at the repository root needs exactly that block — `Api`, `ApiError`,
`load_dotenv`, `choose_credential`, `setting`, `build_ssl_context`, `sign_in`, `identify` —
plus the same credential precedence and TLS handling, because it talks to the same servers
with the same credentials. It also needs each extension's resource ids and one ownership
predicate (the Thinking Slider's `is_ours` / `_writable`).

Two ways to get them:

1. **Copy the block a fifth time** and restate the ids in the new file.
2. **Import it**, and import each `install.py` for the ids.

ADR-0001's self-containment convention is about a *folder* staying droppable: each
`open-webui-<extension>/` is an extension you copy to a machine that can reach the
instance. The uninstaller is not an extension and not in a folder — it is a
collection-wide tool, the sibling of the root `README.md`, `AGENTS.md`, `CONTEXT.md` and
`docs/`, which already live outside every folder precisely because they speak for all four.

Copying would also fail in a way that matters more than duplication: **a copy can drift
silently.** An uninstaller that restates `blackhole_filter` or a precedence rule will keep
working on the day an installer renames a resource — by deleting nothing, or by missing a
credential — and nobody will notice until an admin asks why the plugin is still there.

## Decision

**The root `uninstall.py` imports the canonical copy and each extension's installer; it
does not contain a fifth copy of the block.**

- `load_siblings(root)` loads each `open-webui-<extension>/install.py` with
  `importlib.util.spec_from_file_location`, i.e. as a module, without running its CLI.
  The four installers are constants-plus-functions at module level, so importing has no
  side effects; `tests/test_uninstall.py::test_sibling_imports_are_inert` proves it by
  patching `open` and `socket.socket` around the import.
- All authentication, TLS, `.env` and HTTP work calls into the canonical module
  (`canonical.authenticate(ap, args)`), so the uninstaller cannot disagree with the
  installers about credential precedence or certificate handling.
- Resource ids and ownership rules come from the installers themselves, and
  `check_registry()` asserts the uninstaller's `EXTENSIONS` table still matches them. A
  renamed resource therefore **fails the run**, loudly, with the file and the attribute —
  instead of silently detecting nothing.
- `--extensions-root DIR` lets the require-a-checkout rule be satisfied from anywhere.

ADR-0001 is unchanged: a folder is still self-contained, `open-webui-subagents/install.py`
is still canonical, and a bug in the block is still fixed once and ported across the four
copies. This ADR only says that a fifth *copy* is the wrong answer, and that a
collection-wide tool may depend on the collection.

## Consequences

**Good.**

- One place to fix a credential or TLS bug, and the uninstaller inherits the fix.
- Detection cannot go stale against a rename: it either matches or aborts.
- Removing an extension's objects uses the installer's own notion of which objects are its
  own — including the Thinking Slider's "every option carries exactly `thinking_level`"
  ownership test, which is subtle enough that a restatement would be a bug waiting to
  happen.

**Costs, accepted.**

- `uninstall.py` is not a single droppable file: it needs the checkout (or
  `--extensions-root`). The fleet of per-folder installers keeps that property; this tool
  does not, and never claimed it.
- Importing an installer executes its module level. Safe today and pinned by a test; a
  future installer that runs code at import time breaks the uninstaller, and that test
  says so by name.
- The registry has to be kept in step with the installers. `check_registry()` turns that
  chore into a loud failure at run time rather than a quiet one.

## Reopen this ADR when

- The installers stop being importable modules (for example, if one gains a `__main__`
  guard with import-time work), in which case the ids move to a data file the uninstaller
  reads instead.
- The uninstaller needs to run where the checkout is absent — that is a packaging
  decision (a vendored single file), not a reason to duplicate quietly.
