# Deepening plan

Target architecture and migration order for the ten candidates in the 2026-11-03 architecture review
(`<tmp>/architecture-review-20261103-080627.html`), plus the two findings that did not make a card.

Written from four read-only walks; every file:line citation was first verified against the tree at `d81bbe2`, and re-verified against the working tree on 2026-11-04. Since `d81bbe2` the working tree has moved files under the citations: the installers (+4 lines each; the visualizer is +6/−1, which also carries item 4's email line), the installer tests (~+120), and `tests/test_tool_runtime.py` (rewritten by wave 0); the visualizer's `tool.py` grew 13 lines inside `exportCSS` (wave 0.5). `open-webui-subagents/tool.py` and the blackhole core are unchanged. Refs below therefore prefer symbols, and give a line number only next to its symbol.
Domain and seam names come from [../CONTEXT.md](../CONTEXT.md). Two standing constraints are already
recorded and are **not** reopened here: [ADR-0001](adr/0001-installers-are-vendored-copies.md)
(installers are vendored copies) and [ADR-0002](adr/0002-tolerant-read-single-write.md) (tolerant
read, single write format).

Nothing in this document is committed. Implemented in the working tree, uncommitted: wave 0 items 1–4 (`open-webui-subagents/tests/fx_host.py` and the reshaped `FakeEffects`; the panel-projection checks; `class FakeApi` in subagents and blackhole; the credential-precedence arms), wave 0.5 (the `exportCSS` fix), ADR-0001 step 1 (the four vendored headers), and the two blackhole `AGENTS.md` (the mode-644 / required-install / `FakeApi`-vs-`test_tls` notes that state env fact 2 and the item-3 contract). Waves 1–3 are not started; wave 4 has Card 10 step 1 landed.

---

## Decisions I filled in, since you asked for the design rather than the interview

Overturn any of these and the affected wave changes; the rest hold.

| # | Decision I made | Where it bites |
| --- | --- | --- |
| D1 | Cards 1, 2, 3 are **one** deepening with three landing zones, not three refactors — subject: what owns a run | Waves 0–2 |
| D2 | Three modules, not four: **Run registry** absorbs the "run store" I had considered separately | Wave 1 |
| D3 | **Tests before reshaping.** Wave 0 buys offline execution of the shipping write half before any interface moves | Wave 0 gates 1–2 |
| D4 | The Blackhole core track runs **concurrently** — different folder, no shared state (self-containment convention) | Wave 3 |
| D5 | Card 4's `unknown` end-reason is a **behaviour change**, not a refactor: a truncated child answer would continue instead of ending the run. Flagged for separate sign-off | Wave 4 |
| D6 | Two walk findings that never became cards are folded in: the compaction-block format triplication + version skew, and `search.py`'s unreachable engine/clock | Waves 3a, 3d |
| D7 | Old shallow-helper tests get **deleted**, not kept alongside. Replace, don't layer | Every wave |
| D8 | `CONTEXT.md` and the ADRs live at the repo root, mirroring the root `AGENTS.md` — these are collection-wide docs, and per-folder domain terms stay in each folder's `AGENTS.md` | done |

---

## Wave 0 — Ground truth (no runtime behaviour change)

Everything else in the subagents track is a reshaping of code that, at `d81bbe2`, had never executed
in a test. Buy the ground first.

**Why first.** At `d81bbe2`, `append_turn`, `retarget_turn` and `post_parent_briefing` appeared in the
suite *only as `FakeEffects` definitions* — the real `OpenWebUIEffects` was constructed in exactly two
places, both read-half (`db_effects()` and the 10-module-stub scenario) — and `_terminal_usable`
appeared zero times. (`git show d81bbe2:open-webui-subagents/tests/test_tool_runtime.py` is the
baseline; items 1 and 2 below close it.) `4c09d95` shipped a `NameError` through that hole and was
closed with a **lint**, not an interface. The repo said so itself, in the comment above the pyflakes
gate in subagents' `run_tests.sh` (`no_undefined_names`) — quoted here as it read at `d81bbe2`,
because wave 0 rewrote it in place once `fx_host.py` made its second sentence false:

> Undefined names compile fine and only fail when the line runs. The offline suites use fake effects,
> so the real OpenWebUIEffects methods never execute there. pyflakes catches them.

A lint is a substitute for a test surface, not an equivalent one: it proves no name is undefined, and
nothing about `post_parent_briefing`'s leaf selection, its dual-write ordering, or its transaction
boundary. Reshaping on top of that is refactoring without a net.

**The seam already exists — do not invent one.** Every `Runtime` method takes `fx` as a parameter,
and every installer step function takes `api`. Wave 0 adds adapters, not seams.

1. **Subagents: execute the shipping write half** — LANDED. A third adapter at the `fx` seam: real
   `OpenWebUIEffects` methods over an injected host stand-in, `open-webui-subagents/tests/fx_host.py`
   (`Host`, plus `install(host)` / `uninstall()`). `fx_host.py` is the **single owner** of host-module
   substitution: 21 substitution sites there, zero in `tests/test_tool_runtime.py`. `FakeEffects`
   now keeps only the genuine scripts — `FakeEffects.run_turn`, `is_active`, `wake_parent` — and its
   `__getattr__` delegates everything else to a real `T.OpenWebUIEffects(self.host.request)`.
   Evidence: `scenario_effects_write_half` asserts `create_child_chat`, `append_turn`,
   `retarget_turn`, `post_parent_briefing` (idle and busy parent), `start_task` and `stop_child`
   against the real methods; `scenario_open_webui_effects_terminal_form` drives the real `run_turn`
   and gives `_terminal_usable` its first execution. The test file now holds seven real
   `OpenWebUIEffects(` constructions (against two at `d81bbe2`), and the suite grew from 53 to 56
   scenarios (`scenario_effects_write_half`, `scenario_db_standin_enforcement`,
   `scenario_install_uninstall_roundtrip`). Retired: the 10-module `sys.modules` stub and its
   `finally` restore; the `fake_db` context manager with its `_Node` / `_Table` / `_Stmt` /
   `_Result` / `FakeSession` helpers (~110 lines); `scenario_agent_cache`'s inline 3-module `Models`
   stub (now `Host.set_models`). One method stays unexecuted by design: `wake_parent` is still
   scripted, so the real `OpenWebUIEffects.wake_parent` never runs offline.
2. **Subagents: assert the index rules through the interface** — LANDED. The offset-sliced node
   harness, which hand-redeclared `hasStatus` and `entryChat` so the shipped copies were never the
   ones under test, is gone. `scenario_viewer_one_request_per_tick` now checks the projection the
   panel consumes — one row per run (then `_row_json`; deleted in `824129e`, now `RunRegistry.projection`), and the JSON `render_viewer_html` embeds under
   `PANEL_DATA_ID` — and its node harness cuts the IIFE by named function (`entryChat` up to
   `backoff`), so the **shipped** `merge()` and its real helpers run. `node --check` on the emitted
   script is kept — that part is honest.
3. **Installers: per-folder in-process adapter** (ADR-0001 step 2). Port the thinking-slider
   `FakeApi` shape (`tests/test_filter.py:337-387`) into subagents and blackhole, so the step
   functions and `main()` are driven in-process through the `api` seam. The in-process idea is the
   model; the ported shape is a subclass of `inst.Api` overriding only `call()`, reusing the real
   client's URL/header/error code.
   **Scope this precisely, because the harness carries two unrelated jobs — ~115 lines in blackhole,
   ~143 in subagents, and the sizes differ.** Only the
   *sequencing-over-HTTP* job moves in-process: the threaded-socket harness retires; one thin
   subprocess smoke test covering argparse and exit codes survives, using no socket. The **real
   TLS end-to-end** job must stay on a live
   socket — an in-process `FakeApi` never handshakes, so no fake can prove `--ca-bundle` verifies a
   certificate, that an untrusted cert produces the trust message, or that `--insecure` installs and
   warns. TLS is the highest-risk half of the vendored block, which is exactly why it cannot be the
   half that loses its test surface.
   Verified coexistence: `open-webui-inline-visualizer/tests/install_test.py` already holds an
   in-process `FakeApi` **and** all six `tls:`/`ssl:` checks — three of them (`tls:`) against a
   live self-signed cert, the other three (`ssl:`) pure `build_ssl_context` checks —
   the two are not in tension. First-hand lesson: an earlier pass of this item read as "delete the
   socket harness" and deleted both jobs, losing 3 end-to-end TLS checks in subagents and the whole
   `test_tls` block in blackhole — the suite stayed green while those three checks were missing.
   Recover from `git show d81bbe2:open-webui-subagents/tests/test_install.py`, and keep the
   `shutil.which("openssl")` skip guard so the suite stays environment-robust.
   **Status, 2026-11-04: LANDED.** Both folders drive `main()` through a `FakeApi` subclass of
   `inst.Api`; the only surviving `ThreadingHTTPServer(` in each `tests/test_install.py` sits inside
   `test_tls`, which keeps its `shutil.which("openssl")` guard, and `test_smoke_subprocess` uses no
   socket.
4. **Installers: credential-precedence tests** — LANDED, in all four folders, including the case
   that diverged — CLI `--password` with an email in `.env`. The email line is now in all four
   installers (visualizer `install.py:139`, subagents `:145`, blackhole `:153`, thinking-slider
   `:136`) and is tested green (`open-webui-inline-visualizer/tests/install_test.py:153-156`). The
   visualizer's email line *is* a small behaviour change — a drift-port of the other three
   installers; the rest of wave 0 is ground truth only.

**Done when** every folder's offline suite is green, the three write methods have at least one
assertion each against real code, and no host module (`open_webui.*`, `sqlalchemy.*`) is substituted
from `tests/test_tool_runtime.py` — `fx_host.install` / `uninstall` are its one owner. That last
clause is a property, not a grep count: the file's one remaining module-table write registers the
module under test under its own name (load-bearing for dataclass pickling) and stands nothing in.
The check keys on the substituted module's *name*, because a spelling such as
`getattr(sys, "modules")` defeats a literal `sys.modules` grep. **Status, 2026-11-04: met** — all
three clauses hold in the working tree.

**Verification** — baseline at `d81bbe2`, then the numbers measured on the working tree 2026-11-04

```bash
P=~/.conda/envs/open-webui/bin/python
(cd open-webui-subagents          && PYTHON=$P bash run_tests.sh)
        # d81bbe2: 123/123 tool_logic, 167/167 tool_runtime, 15/15 filter, 101/101 install
        # now:     123/123 tool_logic, 191/191 tool_runtime, 15/15 filter, 106/106 install, "all suites passed"
(cd open-webui-thinking-slider    && bash run_tests.sh)            # 137 passed (unchanged)
(cd open-webui-inline-visualizer  && PYTHON=$P bash run_tests.sh)
        # d81bbe2: 18/18 filter, 30/30 install, 57/58 dom, 35/35 tool_flow, render light+dark PASS
        # now:     18/18 filter, 31/31 install, 60/60 dom, 35/35 tool_flow, render light+dark PASS
(cd open-webui-blackhole          && PYTHON=/tmp/bh-venv/bin/python bash run_tests.sh)
        # d81bbe2: 595 passed -> now: 596 passed, mypy clean on 22 and on 4 source files
```

Four environment facts, each measured rather than assumed. Wave 0 cannot be judged without them,
because each one looked exactly like a broken suite — fact 1's `error: python3 needs pydantic`
(subagents `run_tests.sh:16`) reads the same as a dead suite.

1. There is **no `~/.conda/envs/owui`** — only `open-webui` (Python 3.11.11: pydantic, fastapi,
   playwright, sqlalchemy, regex, pytest 8.3.5, pyflakes 4.1.0, **no mypy**). All four `run_tests.sh`
   scripts test `$HOME/.conda/envs/owui/bin/python`; only thinking-slider's (`run_tests.sh:13-14`)
   also falls back to `~/.conda/envs/open-webui/bin/python`, so the other three need `PYTHON=`
   explicitly or they silently use bare `python3`. Node v24.20.0 is present, so the viewer's node
   checks do run.
2. **Blackhole needs its documented editable install** (`AGENTS.md:31-33`): without it pytest reports 18
   `ModuleNotFoundError: open_webui_blackhole.*` collection errors. That install also supplies mypy,
   which answers the wave-3 concern below — build it once in a scratch venv:
   `python3 -m venv /tmp/bh-venv && /tmp/bh-venv/bin/pip install -e "open_webui_blackhole[dev]"`.
   Its `run_tests.sh` is mode **644**, so invoke it as `bash run_tests.sh`.
3. **The visualizer's browser suites need a browser — RESOLVED.** Playwright 1.49.1 pins chromium
   build **1148**; `~/.cache/ms-playwright` now holds `chromium-1148` +
   `chromium_headless_shell-1148` (i.e. `playwright install chromium` has been run), so the
   prerequisite is met and the visualizer's suite is genuinely checkable — measured: `18/18`
   filter, `31/31` install, `60/60` dom, `35/35` tool_flow, render light+dark PASS.
   Only 3 of the 5 suites `run_tests.sh` runs need chromium (`dom_test`, `tool_flow_test`,
   `render_test`); the live `e2e.py` also launches chromium, behind `--e2e`.
   `render_test` also loads each library from `cdn.jsdelivr.net`, so it needs the network: one run on
   2026-11-04 failed `vega-bar` on `Could not load …/vega.min.js`, and two reruns passed. Rerun
   before reading a `render_test` failure as damage.
4. **The pinned browser's export defect — FIXED in wave 0.5.** At `d81bbe2`, `export: dark tokens
   are last and win over :root` failed (57/58) because `exportCSS` collected custom properties by
   *indexing* `getComputedStyle`, and Chromium **131** (`131.0.6778.33`, the build Playwright 1.49.1
   pins) yields none of them — `cs.length` is 384, zero `--*` — while `getPropertyValue()` resolves
   them. Chrome 147 and 151 enumerate them (67, measured before the fix). `dom_test` is now 60/60
   on Chromium 131. Wave 0's "every folder green" no longer rests on any browser limitation.

---

## Wave 0.5 — The export token fix (behaviour change, authorised separately)

Not part of wave 0: wave 0 changes no *runtime* behaviour, and this does. The project owner authorised it as
its own item after wave 0's contract was settled. It touches one function,
`open-webui-inline-visualizer/tool.py` `exportCSS` (`:521`), plus two checks in `tests/dom_test.py`.

**Defect.** `exportCSS` built the resolved-token `:root{}` block by *indexed* iteration over
`getComputedStyle(documentElement)`. Chromium 131 enumerates no custom properties that way (fact 4
above), so on the pinned browser the block came out empty, and every PNG and SVG export lost all
theme tokens.

**Fix — LANDED.** Token names are now taken by regex (`--[\w-]+` followed by `:`) from the
document's own emitted `<style>` text, unioned with the old index loop so that engines which do
enumerate still pick up tokens set at runtime or from a `<link>` sheet. Each name is then read with
`getPropertyValue()`, and a name that resolves to nothing is skipped.

**Evidence.** `dom_test.py` went from 57/58 — the red check being `export: dark tokens are last and
win over :root` — to **60/60** on Chromium 131. Two new checks hold on any engine:
`export: each token is emitted once (deduped)` and `export: a token not set on :root is skipped, not
emptied`.

**Lesson for assertion design.** The older check `":root{" in css` (`export: resolved tokens block
present`) passed *vacuously* on an empty `:root{}` block, and that is how the defect survived an
earlier review round. An assertion that a container exists is not an assertion about its contents.
The weak check remains in the suite (`tests/dom_test.py:338`); the lesson is carried by the two new
checks, not by removing it.

---

## Wave 1 — Run registry (cards 1 + 3)

One module owns what the system remembers about a run: its record, its live task and locks, and the
parent-side index in chat meta.

**Status, 2026-11-05: LANDED.** `RunRegistry` (`tool.py:432`) owns the entry
shape; `register` (`:609`) the write path (cap, keep-policy, its failure modes); `transition`
(`:670`) the status-plus-persist halves; `for_parent` (`:526`) the tolerant reader; `projection`
(`:558`) the panel row producer; the `spawn` narrowing (`:1643`, over `DelegationRequest` `:404` /
`DelegationRefused` `:420`, with the refusal prose in `Tools.refusal_text` `:2409`); structural
adoption (`_ADOPTED_STATE` deleted; the deny-lists `_PER_GENERATION_STATE` `:2273` and
`_REGISTRY_DELEGATIONS` `:2276` sit just above `_runtime()` `:2279`); the
`scenario_valves_apply_on_next_call` pin; the D7 test collapse; and the `AGENTS.md` refresh.
Every line ref in this section was re-grepped against the frozen tree at `4676d2d`; this is the
final anchor for wave 1.
**Interface.** `register` · `transition(run_id, status)` · `get` · `for_parent` · `projection` —
all landed.
Callers say "this run is now `done`"; they never name `subagent_runs`, `chat`, `note`, or a cap.
The recorded resolution for the interface's hole at the `spawn` site is that **`register`
allocates the run id**, and it is implemented: the reservation block (`if not rec.run_id:`,
`:630-640`) reads the parent's stored index, calls `make_run_id` over that and the live table
(`:637`), and enters the record into `runs` and `launching` with no await between allocation and
entry — `spawn` itself holds no index read (the spawn-narrowing gate, below). `for_parent` cannot
allocate, because it drops the entries it cannot rehydrate (the `owner != user_id` guard in
`for_parent` `:547`), while the run-id collision check (`scenario_run_id_collision`) requires a
bare-string entry with no reachable child to still block its id.

**Absorbs** — the entry-shape, write-path and reader halves landed in `54d96d3` / `db5e9f9` /
`2f0767d` / `4ba63e3`. The seven helpers are now classmethods on `RunRegistry` (`entry_chat_id`
`:459` … `prune` `:502`); `entry_note` `:473` and `entry_agent` `:477` have **no callers at all** —
dead code, not merely test-only — and `entry_status` `:468` was test-only until `_index_write`
took one at `:601`. So as the move landed all three were unreachable from production, which
cheapened it and strengthened D7's deletion case.
`Runtime.index` became `RunRegistry._index_write` (`:589`); the cap policy (`:502-509`, applied
from the `:606` write path) moved with it; the keep-decision comment exists in both places — a
copy is in `_index_write` (`:603-605`), and `Runtime.prune` keeps its own (`:2179-2181`).
`create_child_chat`'s child-side twin is `:1244` (via `RunRegistry.child_meta` `:512`);
`load_parent_runs`' re-derivation became `RunRegistry.for_parent` (`:526-555`). The **ninth
Python-side site** — `spawn`'s direct read of the parent index to seed `make_run_id` — is **gone**:
the id allocation moved into `register`'s reservation block (`:630-640`), so `spawn` no longer
reads the parent index at all. What the `Absorbs` list used to call "not yet" is now done:
`_ADOPTED_STATE` and the `hasattr` adoption loop are deleted (structural adoption, `efc0905`).
The JavaScript re-parser is **not** a Python `projection`; see next.

**The JavaScript re-parser is not absorbed into a Python `projection`.** The panel is a static
embed whose only live data source is the browser's own `GET /api/v1/chats/<parent_chat_id>` (the
`fetch` inside `_VIEWER_JS`'s `refresh()`, `:1041`), and `open-webui-subagents/docs/CONTRACT.md:20` pins one
request per tick — so two readers of the same stored shape must survive, in two languages. ADR-0002's accepted
cost is a permanent tolerant reader inside each deepened module; here that price is paid twice, once
per language, and that is the ADR applied, not drift. What the wave delivers is a single
cross-language assertion against one fixture, not a second Python fold. The honest asymmetry: when
every entry vanishes the JS row degrades to `unknown` (`:1010`) while the Python `projection` still
reads `done` from the record, so the "one assertion" clause is achievable for entry-present moments
only; the vanished-entry moment stays a separate node-only check.

**The reload rule is structural, not enumerated** — landed (`efc0905`). The enumerated
`_ADOPTED_STATE` tuple and the `hasattr` adoption loop are deleted; `_runtime()` (`:2279`) now
adopts every attribute on the old runtime **except** the two deny-lists — `_PER_GENERATION_STATE`
(`:2273`) and `_REGISTRY_DELEGATIONS` (`:2276`) — so a 17th table is adopted automatically with
nothing to update, and the trade-off is the other direction: a NEW per-generation name must be
added to the deny-list, or the adoption carries a stale one. The comment above the deny-lists
(`:2260-2272`) records the crash that made this necessary: `'Runtime' object has no attribute
'swept'`. The churn is on record: `8d10c2e` added `wake_tasks`, `wake_again` and `sweep_task`;
`d81bbe2` removed `index_dropped`. Be precise about what was untested: `_runtime()` itself **does**
run in the suite (via `Tools._rt_for` → `Tools._rt`, always taking the same-`VERSION` early return
at `:2290-2291`); what never ran offline is the adoption arm after it. Commit `48715ee` is the
first execution of that branch. The final form (`293247a`): a reload keeps **this generation's**
`RunRegistry` and carries the old tables into it by reference (pre-registry runtimes are bridged
through `adopt_tables` `:696-706`, called from `_runtime` at `:2306`; the old registry's tables are
carried at `:2321-2323`), never the old registry object — its methods
belong to the old generation.

**Tolerance** (ADR-0002) — landed: the plain-string index entry keeps loading, inside the registry,
behind the interface (`for_parent`). No caller learns it.

**The write path has three failure modes, not one**, and the wave preserves all of them across
`transition` **and** `register` — the terminal half is no longer one fused call: `_finish` calls
`transition_status` (`:1840`) and `_after_terminal` then calls `register` with the terminal label
(`:1850`), while `cancel` (`:2061`) and the stop path in `_drive` (`:1764`) go through
`transition`, and the launch-failed path (`:1705`) through `transition` with `write_parent=False`.
The two different-failure-mode policies are the plan's own rule for `LedgerStore`
stated below (wave 3b): *"Keep both failure modes — they are a policy, not drift — but express them
once"*; ADR-0002 records the same distinction for the ledger's two adapters — they migrate columns
"with deliberately different failure modes" (`:14-17`). Concretely: the child write always swallows and logs ("saving run %s
failed …", `_save` `:587`); the spawn-path index write propagates to `cause="launch-failed"`
(`propagate_parent=True` at `:1700` — the launch's own write is the one that fails it); and the
terminal and cancel index writes are caught and logged through **one format string with a threaded
label** ("could not record %s of %s in its parent", `:648`), with labels "the terminal state"
(`:1850`) and "the cancellation" (`:2061`, `:1764`), falling back to the generic message at
`:650-651`.
The log collapse the planner offered as an acceptable cost was **rejected** — the label threads the
distinction instead, so both operator-visible strings survive verbatim.

**Also in this wave — LANDED.** `spawn` (`:1643`) now takes `fx` plus a `DelegationRequest` plus
who is asking, and returns `RunRecord | DelegationRefused` — the started record, or a refusal
**code**, never prose: the model-facing sentence lives in `Tools.refusal_text` (`:2409`), the one
place that turns the code into the sentence the model reads. `request_health_check` (`:1869`) is
the other caller: it builds the `DelegationRequest` from the target record plus `self.snapshots`
(`:1881-1891`), carrying a comment at `:1887-1888` (the `snapshot=` field) warning that the
snapshot merge is load-bearing:
*"a truthy snapshot overwrites the parent's wake context … which the next briefing wake would use."*
The `spawn` narrowing was on the wave's **critical path, not its tail**: `spawn` was the last
`subagent_runs` site inside `Runtime` (then `:1600`), so the done-when ("`Runtime` holds no
`subagent_runs` vocabulary") was uncheckable until it landed. It is now, and the spawn-narrowing
gate's permanent form is clause 1 of the done-when, below: zero `INDEX_KEY` reads inside `Runtime`
proves `spawn` no longer reads the parent index directly, and the run-id allocation lives in
`register`'s reservation block (`:630-640`). `launching` **moved into the registry** —
`RunRegistry.__init__` owns it (`:455`), `Runtime` exposes a read-only property (`:1609-1611`) — a
deliberate half-payment of wave 2's done-when ("`launching` is one field of the registry"), in
exchange for concentrating its hand-edit sites behind one owner: the spawn-side write is now the
registry's own (`:639`); what stays in `Runtime` is written `:2087` (interrupt), discarded
`:1708` (spawn) / `:2110` (interrupt), read `:2139` (tick) / `:2242` (reconcile_orphans).

**`Limits` is held out of wave 1**, the same treatment D5 (the unknown end-reason) got.
`Tools._rt` (`:2390`) rebuilds `Limits` from `self.valves` on **every** tool call (`:2392-2394`),
so a valve edited in the Open WebUI UI lands on the next call with no reload; construction-only
makes it per-generation and needs a reload — a real, operator-visible behaviour change invisible
to the offline suite. It also collides with structural adoption, since `limits` is per-generation
(it is in `_PER_GENERATION_STATE`, `:2273`). Wave 1 got only a **pin** that valves apply on the
next call (`scenario_valves_apply_on_next_call`, `test_tool_runtime.py:2199`), not the move — the
pin is in the suite (`c8d0b56`).

**Deleted, not kept** (D7) — landed: the per-helper tests for the four pass-through index helpers
(`54d96d3`, alongside the entry-shape landing); the four copies of `T.OpenWebUIEffects = lambda
request: fx` and the four `shared_registry().runtime = rt` registry writes (two via `reg.runtime = rt`,
two via the long form) collapsed into one fixture (`fb42768`, test-only). The reload pin (`48715ee`)
and the deny-list direction (`f0d61cf`) that bracket the structural-adoption work also landed in the
test file.

**What executing this plan changed about it** — five corrections, each found by running the step rather than
reading it. They are recorded because the planner's step text is wrong in all five places, and a
future reader would otherwise re-derive the wrong step. The refs and counts below are as of the
pre-wave tree (`d81bbe2`); at `4676d2d` `Runtime.save` is gone outright (the step-5 shield fix,
`4ba63e3`, deleted it) and `scenario_interrupt_vs_finish` patches `rt._after_terminal`, not
`rt.save`:

- **Step 3 had to re-point seven checks, not five.** `prune_index_entries`, `INDEX_ENTRY_MAX` and
  `INDEX_NOTE_CHARS` all leave module scope with the helpers, so the three cap checks break in step 3,
  not step 4. Actual: two checks deleted, seven re-pointed.
- **Step 4's `save → register` list must not include the launch-failed site** (then `:1504`). That
  write is child-only today; fusing it inserts a parent write the launch never made.
- **Step 4 cannot delete `Runtime.save` outright.** `scenario_interrupt_vs_finish` patches `rt.save`,
  so the name has to survive as a delegation.
- **Step 5's "no behaviour change for the guarded sites" was false, and this is the one that would
  have shipped a bug.** Moving both persistence halves into `transition` moved them *outside* the
  shield, so a cancel racing end-of-turn dropped the briefing and stranded the parent forever.
  `4ba63e3` keeps terminal persistence inside the shield and scopes parent-write failures.
- **Assumption 5's "no parent-blob write" was false too.** `update_chat_meta` always performed a
  row-locked read-modify-write, so "only when the status differs" still cost a write. Fixed with an
  unchanged-meta early return — which needs a *deep* snapshot; a shallow copy broke 11 runtime checks.

Also corrected: there are **12** `self.save(` sites, not the 11 written into the assumption prose.

**Done when**, as executed checks. Clauses 1-2 are now permanent: they run on every suite run as
the "done-when 1/2" checks in `tests/test_tool_logic.py` (the concept-level AST port of
`/tmp/wave1-done-when.sh`, which stays as the by-hand form). The first version of clause 1 grepped
the literal `subagent_runs` inside `class Runtime` and went silently green when step 6 moved the
key to `RunRegistry.INDEX_KEY` — a gate a rename can satisfy measures spelling, not the rule; and
an acceptance bar that cannot fail is decoration, so every extraction is guarded:

1. `Runtime` reads the parent index by **no spelling** — measured over the AST, scoped to the real
   `ClassDef Runtime` span (`:1562-2246` at `4676d2d`): a span under 100 lines fails the check
   rather than reporting a count; an `ast.Attribute` read of `INDEX_KEY` and any `ast.Constant`
   string containing `subagent_run` inside the span are violations; `RECORD_KEY` reads are
   informational (the two record readers — `lineage_of` `:1632` and `startup_sweep` `:2205` — are
   required to read through the constant). **Disclosed blind spot:** a module-level alias (`_K =
   RunRegistry.INDEX_KEY` assigned outside the class, read from inside) is not caught — spelling
   can never be fully closed; an alias assigned inside `Runtime` is caught, because the
   assignment's value is itself an attribute read. Zero violations at `4676d2d`; the nine
   whole-file `subagent_run` occurrences all live outside `Runtime` (the registry's constants and
   docstrings `:435-447`, `:460`, `:590`; the JavaScript re-parser `:952`, `:1002`), and ADR-0002
   keeps the plain-string entry loading. This clause is also the **spawn-narrowing gate** (step
   10): zero `INDEX_KEY` reads inside `Runtime` proves `spawn` no longer reads the parent index
   directly, and the run-id allocation lives in `register`'s reservation block (`if not
   rec.run_id:`, `:630-640`).
2. `_ADOPTED_STATE` is gone *and* no `hasattr(old, …)` adoption site remains — both greps are zero
   at `4676d2d` (the deny-lists replaced the enumerated manifest; see the reload rule above). The
   second half is the property that matters: the guarded loop is what silently skipped a 17th table.
3. A run which **finished and was then pruned** still projects as `done` — a **PROXY** in the
   permanent gate, kept with the same caveat as the working script: the cross-language check's
   `all_done_pruned` moment HAND-BUILT the parent meta and never called `register`/`transition`,
   so deleting its brief+prune lines left the suite green (`57fa7cf` closed that hole by making
   the agreement check read the registry's own write path; the caveat stands as the reason the
   proxy is not the clause). What the clause actually needs — and the only bar worth trusting —
   is the **d81bbe2 canary**, which already lives in the suite as a behavioural test:
   `scenario_index_status_and_pruning`'s `index: a briefed, pruned run keeps its
   terminal entry` (`test_tool_runtime.py:1718`) plus the node-gated fold agreement (`viewer: the
   shipped fold and the registry projection agree on the same parent meta`; on a node-less host
   the Python-side canary check alone is the bar). `projection()` exists
   now (`RunRegistry.projection` `:558` — the single row producer feeding both the JSON payload and
   the noscript rows in `render_viewer_html` `:1079`), so the proxy is evaluable; the canary is the
   bar.
4. **Sweep / docs**: `open-webui-subagents/AGENTS.md`'s WHERE TO LOOK table must be re-anchored in
   the same pass (step 12), not left to drift — done in this sweep at `4676d2d` (`class Runtime`
   `:1562`, `spawn` `:1643`, `_wake` `:1981`, `prune` `:2170`, `schedule_startup_sweep` `:2214`,
   `class Tools` `:2353`, plus the new wave-1 symbols: `class RunRegistry` `:432`,
   `DelegationRequest`/`DelegationRefused` `:404`/`:420`, `Tools.refusal_text` `:2409`, `_runtime`
   `:2279`, `_PER_GENERATION_STATE`/`_REGISTRY_DELEGATIONS` `:2273`/`:2276`).

---

## Wave 2 — Child session and Delivery (rest of card 2)

**Child session** owns one run's transcript end to end: open it, append the next turn, retry the same
turn on another model, read its tail. It holds the message ids inside.

- `run_turn` takes **12 parameters** (`tool.py:1099-1101`), two of them (`um`, `am`) message ids minted
  three methods earlier — at `:1003` / `:1027`, returned from `create_child_chat:1018` and
  `append_turn:1053` — then hand-threaded through `_drive:1516`, `:1523`, re-bound at `:1559`, and
  passed on at `:1594`. `4c09d95` lost one of them; `99d2d7b` added the twelfth. Behind this interface
  the turn becomes a handle, and there is no local to lose.
- The terminal-candidate rule (`:1128-1134`) and the fallback retarget dance (`:1600-1602`) sit with
  the transcript they mutate. `_terminal_usable` got its first execution in wave 0
  (`scenario_open_webui_effects_terminal_form`); here it gets tests at the Child-session interface.

**Delivery** owns "a briefing to this parent, at most once, eventually": the notice ledger, flush
tasks, the single wake task, failure counting, pending retries, and the parent-blob write. It absorbs
`wake_tasks`, `wake_again`, `wake_failures`, `pending_wakes`, `ledger`, `flush_tasks` — six tables and
one concept today. The one-wake rule is described only inside `_wake`'s docstring (`:1780-1792`) and
enforced across `:1793-1819` (claim, hand-off, release) and `:1964-1969` (the retry in `tick`).

`post_parent_briefing` (`:1201-1251`) — leaf selection by "latest finished assistant on the current
branch", a multi-MB blob mutation, a side-table write **outside** the transaction, then a socket
event — gets its rules asserted for their rules, not for their column lists.

**Done when** `launching` is one field of the registry rather than hand-edits — and `tick` /
`prune` / `flush` / `interrupt` each stop iterating several tables. The first half is **half-paid by
wave 1** (`54d96d3`): `RunRegistry.__init__` owns the set (`:455`), `Runtime` exposes it read-only
(`:1609-1611`), and a reload carries it (`RunRegistry.adopt_tables`, `:696-706`; `_runtime`
`:2297-2306`). What remains here is the hand-edit sites that still sit in `Runtime`: written
`:2087` (interrupt), discarded `:1708` (spawn) / `:2110` (interrupt), read `:2139` (tick) /
`:2242` (reconcile_orphans) — the spawn-side write is now the registry's own (`:639`). Turning those
into registry verbs is this wave's work.

---

## Wave 3 — Blackhole core (cards 5, 6, 7 + D6) · concurrent with 1–2

Different folder, no shared state. Ordered lowest-risk first.

### 3a · Split `compile/sections.py`, and one home for the block format

Nine upstream ports share one 2097-line namespace; the deep part is 14 lines (`build_sections`,
`:2084-2097`). Split along the banners the file already declares (`:83 :128 :232 :327 :717 :922 :1106
:1821 :2052`) into `sections/{noise,goals,preferences,commits,outstanding,files,filetouch}.py`, and
hoist the duplicated knowledge into internal `paths.py` and `tools.py`:

- path canonicalisation twice — `:737 :756 :776 :798 :825` **and** `:1129 :1133 :1149 :1153 :1270
  :1304`
- tool recognition twice — `:728`/`:730` **and** `:1632 :1707 :1787`

"Treat `apply_patch` as a write" is a two-place edit in one file today.

Interface shrinks **16 exports → 3** (`build_sections`, `BuildSectionsInput`, `filter_noise`).
Verified: outside `sections.py`, the other 13 appear only in `compile/__init__.py`'s re-export list,
one docstring, and one `TYPE_CHECKING` import (`compile/brief.py:29`, erased at runtime) — their
callers are tests. Pure move; no behaviour change.

**With it (D6):** one module owning the compaction-block format. `_SEPARATOR` is duplicated verbatim
(`pipeline.py:54` and `brief.py:510`), `SECTION_HEADERS` too (`pipeline.py:52`, `brief.py:513`), and
`format_summary` (`brief.py:531-535`, `:542`) then ignores both and hardcodes the same five titles as
literals — so the header list exists **three times**, one of them in the renderer that defines the
format, while `pipeline.section_headers()` parses against *its* copy. Skew is silent. This also
dissolves the `sections` ↔ `brief` import cycle, currently held apart only by a `TYPE_CHECKING`
import and a string annotation. Fix the version skew in the same pass: `__version__ = "0.1.1"`
(`__init__.py:31`) against `version = "0.1.0"` (`pyproject.toml:7`).

### 3b · Cut `LedgerStore` along who calls it

The seam is real — two production adapters (`SQLiteLedgerStore:219`, `_OpenWebUILedgerStore:562`) —
but the interface is 13 methods for a 4-method job. Verified by call-site census: the core package
touches only `append_entry`, `list_entries`, `get_state`, `save_state`; nine more are the plugins';
`table_names` has **zero** production callers (only `tests/test_ledger_store.py:29`).

- **Ledger port** (4 methods) for the core; **Maintenance port** for the lifecycle/settings surface.
- `ensure_schema()` **on** the interface, so `create_all` (`:503-510`) — an `isinstance` ladder into
  privates with a `TypeError` else-branch — disappears. Today a third adapter, including any test
  fake, cannot be constructed at all. `ThrowingAppendStore` (`tests/om/test_runtime.py:174`)
  hand-writes delegating methods and still is not one.
- The orphan-sweep and add-column policies written **once**, parameterised by a tiny "run this
  statement, give me rows" adapter. Today: `delete_orphans` docstrings character-identical
  (`:442-451` vs `:799-808`), body similarity 0.74; `delete_user` 0.63; the empty-set /
  `allow_empty` / 500-chunk rule twice (`:471-472`, `:830-831`); migration twice with deliberately
  different failure modes (`:248-266` re-raises, `:576-612` logs). Keep both failure modes — they are
  a policy, not drift — but express them once.
- Host DDL registration (`:516-560`) moves next to the host import, away from the protocol.

### 3c · Name the worker contract

`ChatAdapter` is the model: one method, one production adapter, **eleven** test adapters, with
`call_model` (`om/model_call.py:356`) deep behind it. The worker contract above it throws that away —
`RunObserver = Callable[..., Awaitable[…]]` (`om/runtime.py:136`) erases a **9-parameter**
signature — `model_id`, `chunk`, `prior_observations`, `prior_reflections`, `adapters`,
`context_window`, `max_observations`, `max_tokens`, `fallback_timestamp`, as `run_observer` declares it
in `om/agents/observer.py`. So the contract exists only in the closure at `om/runtime.py:446-455`, and
the tests prove the cost by redeclaring all nine — twice, in `make_recording_run_observer`
(`tests/om/test_runtime.py:214-222`) and in `test_frozen_clock_observer_runs_get_monotonic_created_at`
(`:717-725`) — then asserting through a captured kwargs dict (`test_max_observations_forwarded_to_observer`, `:503-504`).

- Per-worker interface (protocol or request object mirroring `ModelCallRequest`);
  `adapters: Sequence[ChatAdapter]`, not `Sequence[object]` (`:147`).
- `run_cycle`'s ordering (`:634-666`: guard → clock → state → retry-gate → observer → reflector →
  dropper) moves behind the interface instead of into its docstring; the retry gate is checked a
  second time inside `should_observe` (`:187-194`), so `filter.py:370` — verified as the only
  production `RuntimeDependencies` constructor — must know both.
- `_update_state` (`:217`) promoted: it is already the parent's read-modify-write primitive, imported
  across the package by `action.py:20`. Same recurring mistake as `create_all` reaching into privates.

### 3d · Make `search.py`'s guarded depth reachable

`_REGEX_ENGINE` (`:129-131`) is a module global, so tests alter behaviour from outside:
`monkeypatch.setattr(search_module, "_REGEX_ENGINE", None)` (`tests/test_search.py:403`, `:424`) and
`monkeypatch.setattr(search_module.time, "perf_counter", …)` (`:445`) — reaching through the module
into the `time` import. Engine and clock become parameters of `search_entries` (`:810`), defaulting
to today's globals: an internal seam with two adapters (`regex`, stdlib `re`) that the existing tests
drive without patching. `_assistant_tool_call_ids` (`normalize.py:224`, imported by `search.py:50`)
gets a real name or moves to 3a's shared `tools.py`.

**Wave 3 done when** `mypy --strict` is green, a store fake is a 4-method object, `create_all` and
`_ADOPTED`-style privates are gone from the core, and no test patches a module private.

**Verification.** Blackhole's `run_tests.sh` runs compileall + pytest + **mypy**, and 3c is a typing
change, so mypy is its proof — do not skip those two steps. They do run here: the editable install in
wave 0's fact 2 puts mypy in `/tmp/bh-venv`, where both mypy steps report `Success: no issues found in
22 source files` and `… 4 source files` on the untouched tree. Treat that pair as the 3c baseline.

---

## Wave 4 — Independent, any time

**Card 8 · Bundle.** Embed, splice and idempotency are three invariant clusters across
`build_bundle` (`install.py:370-382`), `bundle_plugin` (`:399-404`), `_BLOB_LINE` + `same_content`
(`:384-387`) and `FUTURE_IMPORT` (`:348`). A caller must know the anchor line is present *and* first
or install dies at `:401-402`; the digest covers the hook too; zlib output is machine-dependent so
equality must ignore the blob line. One `Bundle` module, three verbs, one accessor, so "ignore the
blob, trust the digest" is stated once. Splice stays an operation — plugins must remain
independently uploadable single files.

Two verified aggravators: `bootstrap.py:1` reads *"generated by install.py from bootstrap.py; do not
edit"* on a file that is hand-maintained, and `alt_bundle` (`tests/test_install.py:698`) hand-builds bundle
preambles by concatenating `_BLACKHOLE_BUNDLE_DIGEST = …` with the raw bootstrap source — so the
splice format exists twice, once outside `install.py`. The hook itself **is** well covered
(`BUNDLE_PROBE`, `tests/test_install.py:669`, invoked `:745`: version arbitration, broken-bundle restore, downgrade refusal, live-task
migration); the fix is to build its variants through `Bundle` rather than by string assembly.

Smaller, same area: `_get_store()` is byte-identical across all four plugins — verified, one md5 for
`filter.py`/`tool.py`/`action.py`/`event.py`, docstring included — and the no-op-default trio can
move into the core. The `try/except Exception: _CORE = False` guard **cannot**, because it must work
when the core is absent.

**Card 9 · Fill.** Three placeholder mechanisms coexist in `inline-visualizer/tool.py`: `__X__` +
`.replace()`, `%(cdn)s` (which is *not* %-formatting), and an f-string where braces must be doubled.
Verified order hazard, in `build_library_document`: the `__MERMAID_SRC__` / `__SPEC__` replaces
(`:1143` / `:1146`) insert the model's own spec, then the next statement (`:1148`) replaces `%(cdn)s`
and `__H__` over the result — so a spec containing the literal `__H__` is corrupted. (At `d81bbe2`
these were `:1130` / `:1133` / `:1135`; wave 0.5 shifted them by 13.) No assertion exists that a token
survived, so a typo'd placeholder ships literally. One `fill(template, values)` per document: raises
on a leftover token, never re-scans inserted content, `%(cdn)s` → `__CDN__`. Write the escaping
contract on `build_document` — *body is raw by design, everything else escaped* — and leave the
model-generated raw insertion alone; that is the point of the tool. The escaping at that seam is
already tested (`tests/tool_flow_test.py:120-129`).

**Card 10 step 1 · Vendored headers** — LANDED (uncommitted). One comment per installer naming
the block vendored and the canonical copy (ADR-0001): `# Vendored copy (ADR-0001): …` near the top
of each of the four `install.py`. Documentation only.

**Card 4 · End-reason `unknown` — needs its own sign-off (D5).** `filter.py:27-34` and
`tool.py:1265-1272` are a verbatim-duplicated `shared_registry()`, with `SHARED_MODULE` declared
twice (`filter.py:22`, `tool.py:46`) because neither file may import the other. The registry then
serves three unrelated purposes behind `hasattr` guards, with TTL and cap in the filter
(`:23-24`, `:42-46`) and pop-once in the tool (`:1277`). The consequence:
`run_turn` folds it as `msg.get("finish_reason") or take_finish_reason(…)` (`:1141`), so "the host
said `length`" and "no filter was watching" both arrive as `None`, and `next_turn` (`:327-345`) reads
`None` as a clean stop — **a truncated child answer silently ends the run.** Making `unknown`
expressible fixes that, but it changes run outcomes, so it is not a refactor. Ship it behind its own
decision, with the continuation path tested. `_terminal_usable` (`:1075-1097`) should join the same
caching seam: it does a per-candidate host-config read on the hot path and did not use the cache 200
lines away.

---

## What survives, and what dies

Per `/codebase-design`: "old unit tests on shallow modules" become waste once tests at the deepened
interface exist. Delete them; do not stack them.

| Dies | Replaced by |
| --- | --- |
| ~~Offset-sliced node harness for `merge()`~~ — **done, wave 0 item 2** | `RunRegistry.projection` / `render_viewer_html` checks (`_row_json` deleted in `824129e`), and a node harness that runs the shipped `merge()`, in `scenario_viewer_one_request_per_tick`; registry-projection assertions **landed in wave 1** |
| Tests of the four pass-through index helpers | Registry interface tests |
| ~~10-module `sys.modules` stub + its `finally` restore~~ — **done, wave 0 item 1** | `fx_host.Host` with `fx_host.install` / `uninstall`, behind `FakeEffects.__getattr__` |
| ~~`fake_db` and its `_Node` / `_Table` / `_Stmt` / `_Result` / `FakeSession` helpers~~ — **done, wave 0 item 1** | `fx_host`'s `_Statement` / `_Session`, asserted through `host.statements` |
| ~~`scenario_agent_cache`'s inline 3-module `Models` stub~~ — **done, wave 0 item 1** | `Host.set_models` |
| 4× `T.OpenWebUIEffects = lambda request: fx`, 2× `shared_registry().runtime = rt` | One fixture (wave 1) |
| ~~Threaded-socket harnesses of ~115 / ~143 lines, twice (`subagents`/`blackhole` `test_install.py`)~~ — **done, wave 0 item 3** | In-process `FakeApi`; `test_tls` and `test_smoke_subprocess` kept |
| `monkeypatch` of `search_module._REGEX_ENGINE` / `.time.perf_counter` | Engine and clock as arguments |
| `ThrowingAppendStore`'s hand-written delegations | A 4-method fake satisfying the Ledger port |

Kept, and deliberately: the tolerant readers for legacy shapes (ADR-0002); the `try/except` core
guard in each plugin; the raw model-body insertion in the visualizer; `node --check` on the emitted
panel script; the subprocess installer smoke test (argparse and exit codes are real interface).

---

## Order at a glance

```
Wave 0  ground truth .................... adapters at existing seams, no behaviour change  [LANDED]
Wave 0.5 exportCSS token fix ............ behaviour change, authorised separately         [LANDED]
   │
   ├── Wave 1  Run registry ............ cards 1 + 3
   │      │
   │      └── Wave 2  Child session ..... rest of card 2
   │                   Delivery
   │
   └── Wave 3  blackhole core (3a → 3b → 3c → 3d) ... runs concurrently with 1–2

Wave 4  cards 8, 9, 10-step-1 ......... independent, any time  [10-step-1 LANDED]
        card 4 ....................... independent, needs separate sign-off (D5)
```

Waves 1–2 and wave 3 touch different folders and share nothing, which is the point of the
self-containment convention. Each wave is independently revertable: no step depends on a stored
format changing (ADR-0002), and each ends with its own folder's suite green.

---

## Appendix — the ten candidate cards
Two reviews ran on 2026-11-03. **This plan's `Card N` numbering is the first review's**
(`<tmp>/architecture-review-20261103-080627.html`), which is ephemeral; this table is therefore the
plan of record for the ten candidates. The later review (`…-082449.html`) reordered the same work,
dropped card 9 and added one candidate (below). Its rank is the last column, and it **does not
change any wave** (ruled 2026-11-03: the re-ranking is emphasis). The two reviews do not open the
same way: the first recommends starting with card 1 (the index owner) and calls card 2 the
higher-severity problem; the later leads with card 2's first half, the `fx`-seam adapter. Wave 0
already does that first, under D3, so the reordering moves no wave.
Strength is quoted from the first review. Dependency tags use the deepening guide's four categories.
For cards 1 and 7 the first review wrote *ports & adapters* and *mock*, the guide's alternative names
for *remote but owned* and *true external*; the table uses the later review's re-assessed tags for
those two (*in-process*, *remote but owned*) instead.

| Card | Candidate | Strength | Dependency | Later review |
| --- | --- | --- | --- | --- |
| 1 | Give the parent run index one owner | Strong | in-process | rank 2 |
| 2 | Host-effects interface is 24 wide; its write half has never run | Strong | remote but owned | rank 1 |
| 3 | A manifest stands where a module should (`_ADOPTED_STATE`) | Strong | in-process | rank 3 |
| 4 | Make "nobody was watching" expressible at the filter seam | Worth exploring | in-process | rank 8 |
| 5 | Cut `LedgerStore` to what its callers need | Strong | local-substitutable | rank 5 |
| 6 | Split `sections.py` along the banners it already declares | Strong | in-process | rank 4 |
| 7 | Name the worker contract — `Callable[…]` erased it | Worth exploring | remote but owned | rank 6 |
| 8 | Three invariant clusters behind one text splice (Bundle) | Worth exploring | in-process | rank 7 |
| 9 | One fill discipline for three placeholder syntaxes | Worth exploring | in-process | dropped |
| 10 | ~900 vendored installer lines; the shared module is the wrong fix | Speculative | in-process | rank 10 |

The later review added one candidate the first never carded — *absorb the Blackhole plugin prologue,
four identical copies of a lazy store* (its rank 9). It has no card number because the first review
had none for it. Its substance is already in the body: the "Smaller, same area" paragraph under
Card 8 (`_get_store()` byte-identical in four plugins), scheduled with the small cards in wave 4.
