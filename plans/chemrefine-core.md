# Implementing `chemrefine-core` in Rust

**Status** — Proposed engineering plan for the Python behavior at `fe745690`. The first
milestone ends with a tested Rust planner running in CI. Shipping it is a separate decision.

**Goal** — Make ChemRefine's rules for restarting work explicit enough that a future
change cannot quietly authorize a new calculation, discard a valid result or lose a
pending failure. A user should be able to start a run with the current release, resume
it with a release containing the core, and go back again without migrating anything.

## 1. Start with one decision

Given a validated workflow and a recovery action whose target Python has resolved,
**which steps must be discarded, which may submit work, and where may reporting stop?**

This is a useful first boundary because the inputs are small, all six actions exercise it,
and a wrong decision can cost an entire run. It needs no scientific dependencies. Test
the Rust answer against the current handlers before changing a single live call site.

| Responsibility | Owner during migration |
| --- | --- |
| Parse CLI, legacy forms, YAML, step names, GUI and agent requests | Existing Python entry points and configuration models |
| Translate a resolved action into a plan, derive mode permissions, decide how to advance after a step | Rust candidate, Python reference |
| Collect evidence about files, jobs, engine capabilities and results, in the existing order | Python |
| Decide which evidence permits reuse, retry or refusal | Subsequent Rust increments, one decision at a time |
| Hold locks, check leases, invalidate, prepare, submit, parse, write, report and raise public errors | Python throughout this plan |
| Chemistry, scientific algorithms, engine adapters, NumPy/ASE objects and provider SDK calls | Existing implementations throughout |

The core should have no way to submit a job or modify a path. Keep the engine boundary in
[`engines/api.py`](../src/chemrefine/engines/api.py) and the run-tree write boundary in
[`io.py`](../src/chemrefine/io.py). Keep external libraries, including ORCA, PySCF and
Qiskit, out of the Rust dependency graph. Leave the ExtOpt validation fix, numerical
optimization and any change to the cache format for independent work.

## 2. Freeze the user contract

Treat each row as a release criterion. Compare the same revision in both modes so that a
package version change cannot explain a difference.

| Surface | What must stay the same |
| --- | --- |
| Installation | Existing package name, extras, Python support, source and editable installs, managed backend environments and working offline installations. No new user command, compiler, download at first use, configuration key or environment variable. |
| Interfaces | CLI arguments and defaults, legacy translations, Python import paths, signatures, return types, exception classes, exit codes, log levels and actionable messages. Preserve action order, labels, descriptions, target metadata and schema seen by the GUI, MCP and agent. |
| Execution | Same preflight checks, job identities, inputs, retry budgets, ordering constraints, CPU/GPU accounting, cancellation behavior and scheduler calls. No speculative submissions, even in comparison tests. |
| Results | Same parent and child IDs, order of survivors, energies, geometries, convergence flags, failure reasons and cache-hit indicators. Existing filters, rounding, random seeds and normal-mode calculations remain in Python. |
| Files | Same paths, schemas, fingerprints, version rules, manifests, array sidecars, ledgers, attempts, logs, XYZ ensembles and `steps.csv`. Preserve which files stay untouched. No Rust-specific state, metadata field or migration command. |

Use [the architecture](../docs/internals/architecture.md), [recovery behavior](../docs/running/when-a-run-fails.md)
and [cache rules](../docs/running/caching.md) as the starting specification. When prose,
tests and observed behavior disagree, record the discrepancy, keep the existing path
active and resolve it separately. Never fold a behavior fix into the port.

## 3. First milestone — action planning and step transitions

### Action contract

Keep [`recovery.execute`](../src/chemrefine/recovery.py), `Action`, `_DESCRIPTIONS`,
`_HANDLERS`, `resolve_target`, `_resolve_target_or_last` and `_nms_target` in Python.
The current [configuration](../src/chemrefine/config.py) validates a nonempty sequence
numbered 1 through N. Pass the actual ordered step numbers and a target only for
scoped actions. Direct calls to `execute` with `RUN` or `RESUME` currently ignore
any supplied target. Preserve that behavior and send an absent target to Rust.
Rust never receives the raw selector. A numbered step, a decimal string and a name
retain their existing interpretation, including Unicode decimals, invalid types and
ambiguous normal-mode sampling (NMS) targets.

| Action | Target when omitted | Discard before pipeline | `RunPlan.default` | Overrides | `stop_after` |
| --- | --- | --- | --- | --- | --- |
| `run` | Whole workflow | All steps in order | `EXECUTE` | None | None |
| `resume` | Whole workflow | None | `RESUME` | None | None |
| `rerun` | Last step | Target only | `RESUME` | None | None |
| `rerun-errors` | Last step | None | `CACHE_ONLY` | Target and every later step use `RESUME` | None |
| `rebuild-cache` | Last step | None | `CACHE_ONLY` | Target alone uses `REBUILD` | Target |
| `rebuild-nms` | Sole NMS step | None | `CACHE_ONLY` | Target alone uses `REBUILD` | Target |

Discard means the existing `invalidate_step → cache.discard_step` sequence. It removes
the results document, array sidecar and manifest. Preserve the failure and job-lease
ledgers. `rerun` can still cause other steps to compute if their inputs no longer match.
`rerun-errors` still reads and describes the target's ledger when it is empty or carries
only failures resolved under `skip` or `best`. That observation does not change its plan.

### Mode contract

Keep the public [`StepMode` and `RunPlan`](../src/chemrefine/step.py) vocabulary.
These are three distinct questions. A mode that cannot submit may still halt a run.

| Mode | May submit | Calls `run_step` in ordinary routing | May halt on pending `stop` failures |
| --- | --- | --- | --- |
| `EXECUTE` | Yes | Yes | Yes |
| `RESUME` | Yes | Yes | Yes |
| `CACHE_ONLY` | No | Yes | No |
| `REBUILD` | No | No, calls `rebuild_cache_step` | Yes |

Keep the defaults of `pipeline.run(config)`, `RunPlan()` and `run_step(...)` at
`RESUME`. Of the six actions, only `run` requests a fresh start. Direct Python callers
may construct custom plans. Preserve their exact mappings, defaults, `for_step` and
`best_effort` behavior. Initially route all caller-supplied plans through Python.

**Worked example.** Assume each completed step yields survivors and no required halt.
In a three-step workflow, `rebuild-cache 2` must serve step 1,
reparse step 2 and try to report step 3 from cache. A missing usable cache at step 1
is an error. At step 3 the same `NoUsableCacheError` ends reporting successfully with
the current repair hint. No step can submit. In contrast, `rerun-errors 2` must reach
step 2 past a valid step 1 cache with pending failures and can run step 3 after repair.

### Preserve the order of observable effects

Use the existing control flow in [`pipeline.run`](../src/chemrefine/pipeline.py) as the
executor. The following sequence doubles as the expected event trace.

1. Look up the action, acquire the output lock and check for surviving jobs. A refusal
   precedes any action-specific discard. Keep the lock and job check inside
   `pipeline.run` too. This is a second, reentrant acquisition through `execute` and
   the only acquisition for a direct pipeline call.
2. In the handler, resolve the target and retain existing ledger reads and messages.
   Have the selected planner return a complete, validated plan before the first discard.
   Python applies each requested discard exactly once, then calls `pipeline.run`.
3. Pass the same submit-capable step subset into backend, engine and batch preflight.
   Preserve dispatch resolution, warnings and bootstrap order. A rebuild can run where
   the original backend is unavailable.
4. Resolve the step mode. Within a rebuild's reporting tail (`step > stop_after`),
   call `run_step` and catch only `NoUsableCacheError` there. Preserve other exceptions.
   Otherwise dispatch according to the mode table.
5. For a completed step append its outcome, write its CSV summary, advance the state,
   then check pending failures. Read the ledger only if policy and mode permit a halt.
   Apply the empty-survivor stop last. A halted step keeps its successful results and
   report. An empty step with pending failures must still halt if required.

## 4. Rust and Python interface

Proposed paths are repository-relative. Add them incrementally.

| Path | Purpose |
| --- | --- |
| `rust/Cargo.toml` and `rust/Cargo.lock` | Internal workspace and reproducible dependency resolution |
| `rust/chemrefine-core/src/{lib,plan,transition}.rs` | Pure Rust types and deterministic decisions, initially standard library only |
| `rust/chemrefine-core/tests/` | Independent expected plans, transition tests and invalid input tests |
| `rust/chemrefine-python/` | Separate private PyO3 binding used by the comparison job |
| `rust/parity/` | Python comparison harness, dedicated to a checkout with Rust built |
| `tests/test_recovery.py`, `tests/test_pipeline.py`, `tests/test_step.py` | Python-only contract tests that also travel in the source distribution |
| `src/chemrefine/_workflow.py` | Later private adapter for a tested candidate build. No native import during the initial milestones. |

### Minimal decision API

Use private Rust fields and checked constructors. `StepId` is a positive, in-range
index into this workflow. A `ResolvedAction` enum has two whole-workflow variants and
four variants carrying a checked target. Represent `Run`, `Resume`, `Rerun(target)`,
`RepairFrom(target)` and `Rebuild(target)` as internal plan shapes. Both rebuild
actions share the last shape after target validation. Derive discards, overrides and
the reporting boundary from the shape so they cannot be assembled independently.

| Proposed operation | Input | Output |
| --- | --- | --- |
| `plan_v1` | Ordered step numbers, action token, resolved target or absent | Ordered discard list, default mode, ordered step/mode overrides, optional reporting boundary |
| `mode_rules_v1` | One mode | Submission permission, ordinary route and halt eligibility |
| `report_scope_v1` | Step number and optional `stop_after` | Required or best effort. Python catches only `NoUsableCacheError` in the latter scope. |
| `after_step_v1` | Mode, failure policy, survivor presence, ledger status when eligible | Request a ledger read, halt for pending failures, stop empty or continue |

For `after_step_v1`, distinguish `NotRead`, `Empty` and `Pending`. When the mode and
policy require evidence, return `ReadLedger` once for `NotRead`. Python performs the
existing read at that point, propagates its errors, then calls back with the answer.
This preserves short-circuiting. Passing an eagerly populated record of every possible
fact would introduce reads that can fail on paths that never read those files today.

Use exhaustive matches without catch-all success arms. Forbid unsafe code in the pure
crate. Return typed `Result` errors for invalid input. Keep file paths, user strings,
Python exceptions and engine objects in Python. Reject unexpected tags, booleans as
indices, integer overflow, duplicate steps, gaps, out-of-range targets and malformed
output at the private boundary. No unchecked narrowing or panic as control flow.

For the first binding use ordinary Python values with versioned function names and an
explicit contract version. The binding converts values only. For example, after Python
resolves step 2, the decoded result for `rerun-errors` on three steps is

```json
{
  "discard": [],
  "default": "cache-only",
  "overrides": [[2, "resume"], [3, "resume"]],
  "stop_after": null
}
```

This illustrates the in-memory contract. It never goes into the output tree. Reconstruct
the existing `RunPlan` and `StepMode` objects. Preserve Python's public error messages
and exception chaining. Check the expected contract version before selecting the
binding. Reject an invalid decision before any resulting write or submission. A binding
fault must never be translated into a cache miss or permission to recompute.

**Enforcement limit.** Rust can rule out impossible combinations inside the core.
Python still controls the actual executor. Retain an independent check at the point
where work can leave the process. The rebuild and cache-only executors must have no
submission route. Test that with a submit spy that fails immediately.

### Connect one planner to the existing executor

Introduce a private Python `Planner` protocol with these four methods when testing the
candidate executor. Extract the existing decisions into the reference implementation
only after capturing their behavior. Keep each handler's target lookup and messages
in place. At its existing planning point, have the handler call a shared private
helper that obtains the plan, checks it against the requested action and applies it.
In particular, neither rebuild action may return discards or a submit-capable mode.
Check that `rerun` discards exactly the requested step and that `rerun-errors` cannot
discard anything or submit before the target.

Keep the selected planner in a run-scoped context, reset in `finally`. The nested
pipeline call reuses that context. A direct entry without a context retains the
Python defaults. Leave `StepMode` methods callable as before and keep their exhaustive
Python matches as the reference. In the candidate path derive preflight and execution
permissions from the same validated rules. Keep `StepOutcome(state, cache_hit)`
unchanged. Test nested runs, concurrent independent runs and a failed call followed
by a clean one to detect selection leaking across calls.

## 5. Extend recovery in small increments

Start this work only after the first planner matches Python. Keep each decision at
the point where Python already has the evidence. Preserve the distinction between
data that is missing, data the account cannot read, and data known to be wrong.

### A. Choose the next recovery route

Work from [`step.run_step`](../src/chemrefine/step.py), `_cached_outcome` and
`_incremental_step_outcome`. Keep [`cache.StepKey.of`](../src/chemrefine/cache.py)
and all file reads in Python. Derive the step key once. Pass observations to Rust as
closed alternatives such as `CacheMiss`, `ValidHit` and `InvalidNativeProduct`.
Give each mode its own permitted outputs. A failed adoption check must never turn a
rebuild into a calculation.

| Observation | Decision to preserve |
| --- | --- |
| Execute requested | Skip the cache and incremental routes. Use the existing full-step or whole-product executor. |
| Rebuild requested | Use the dedicated rebuild path. Check required templates, NMS requirements and manifest before parsing. |
| Candidate cache absent, corrupt or mismatched | Preserve `load_if_valid`'s miss semantics. Resume can inspect the manifest. Cache-only follows the current diagnosis and repair hint. Do not catch all subsequent `CacheError` exceptions as misses. |
| Valid cache | Only now read the failure ledger and validate required native outputs for the applicable rows. A clean hit is refiltered even when the failure policy changed. |
| Required native product unusable | Resume logs and considers the next recovery route. Cache-only raises the existing `NoUsableCacheError`. |
| Failures and compatible policy | Resume repairs pending `stop` failures. Cache-only leaves them alone. Under `skip` and `best`, resolved failures remain visible. |
| Failures and stored policy conflicts | Crossing the `best` backfill boundary, or encountering an unknown stored policy, requires repair under the current policy when submission is allowed. Cache-only cannot serve that result. |
| Resume lacks a usable cache and has no manifest or no jobs | Follow the current full execution path. A nonempty manifest missing the applicable provenance instead causes a named refusal. |

For a valid hit that needs repair, preserve the distinction between ordinary
`_resubmit_failed` and `nms.reattempt_nms`. Read the current outputs before choosing
the jobs. A prior ledger alone cannot describe a retry interrupted after archiving.

### B. Decide which outputs can be reused

Use separate data types for per-structure rows and a single product for the whole
ensemble. Only connect the row planner after the cache route is proven equivalent.

- **Regular resume.** Compare each current parent ID and row key with stored provenance.
  Reparse matches at their recorded paths. Recompute new or changed rows, omitting
  removed parents. Keep the existing sort of changed IDs, manifest order for adopted
  jobs and parent order for final results. Archive stale outputs before stamping the new
  manifest. Pass already archived rows through without archiving them twice.
- **Explicit rebuild.** Refuse proven mismatches, including missing or extra parents in
  a stamped manifest. Retain explicit adoption of legacy manifests without provenance
  where the current command permits it. Never infer that an unknown key is a match.
- **Whole-product steps.** Mirror `_adopt_product`, `_unfinished` and
  `_finish_artifact_step`. Resume requires matching provenance and evidence of completion
  to adopt. Preserve a rebuild's warning for an explicitly adoptable but unverified
  product and refusal of a proven failed job. Preserve the difference between a product
  that fails engine validation, a parser error and a file the account cannot read.
- **NMS.** Preserve the separate search and criterion keys. A changed search invalidates
  old displaced geometries for rebuild. A changed criterion permits reassessment.
  Carry the old search stamp until the new resolution and cache exist. Preserve
  record → seal → promote ordering during execution. A rebuild can report an unpromoted
  winner and must leave the canonical output in place. Leave mode selection, random
  draws, displacements and winner ranking in [`nms.py`](../src/chemrefine/nms.py).

### C. Classify retries and finish a step

Use the existing [`FailureKind`](../src/chemrefine/state.py) vocabulary. Make a
table-driven test cover every member, including the two NMS-specific outcomes and
the generic failure. Check whether the outcome arose during a fresh run, a retry
or recovery of an interrupted job. The same failure can require different action.

| Situation | Required behavior |
| --- | --- |
| Ordinary recovery sees an output missing, truncated or terminated abnormally | Where resubmission is permitted, regenerate the input and run the unusable row. A fresh failure does not automatically get the same recovery pass. |
| Current output is unreadable | Preserve it and report the failure. Never archive or resubmit a matching row solely because access failed. A row already known to be stale follows the provenance rule. |
| Calculation did not converge | Only allow a convergence retry from an available best geometry with unused retry budget. Preserve the existing no-geometry outcome. |
| One completed job yields both good frames and a failed frame | Permit an ordered sequence of follow-ups. `_QueueSink.on_complete` can enqueue a retry and then child jobs. Track the budget once per origin per scope. A child round cannot recursively earn another round. |
| Step ends with failures | `stop` keeps successes and may halt after reporting. `skip` keeps successes and continues. `best` uses the best available geometry or the submitted geometry under existing rules. Preserve failure records in all three cases. |

Start by extracting the decision currently expressed by `_NOT_RESUBMITTED` and
`retryable_best` in [`lifecycle.py`](../src/chemrefine/lifecycle.py). Require a
specific decision for each new failure kind. Keep parsing, geometry selection, retry
claims, queue operations, job preparation and ledger writes in Python. Return an
opaque reference to the selected existing geometry, never a copy of an ASE object.

Keep `lifecycle.finalize` as the only commit path. Add current failures to a readable
ledger before saving, then apply policy, preserve parent order, save the cache and
only then remove repaired failures. Preserve how an unreadable prior ledger stays
in place until the save succeeds. The proposed core has no authority to reorder
these writes. Crash consistency still depends on the Python protocol and filesystem.

## 6. Delivery sequence

Each row is an independently reviewable change. The last three rows can be split
further by decision. No production call site changes planner before its own checks pass.

| Change | Deliverable | Exit condition |
| --- | --- | --- |
| 1. Capture current behavior | Python tests around the existing handlers, mode methods and pipeline boundaries. Record ordered effects in memory. No runtime refactor. | All actions, modes, defaults, refusal paths and the three-step examples pass against the unchanged package. |
| 2. Build the pure crate | Add the workspace, plan shapes, checked IDs, permissions, transition functions, Rust tests and dedicated CI job. | All plans are deterministic. Invalid combinations are rejected. Tests catch a deliberately inverted permission or reporting boundary. No Python build change. |
| 3. Compare the planners | Build a private binding in isolated CI. Call both implementations with the same observed inputs. Fail the job if the native module is absent or a comparison is skipped. | Zero differences in the plan, requested reads, transitions, errors and ordered effects for the complete comparison suite. Only Python acts. |
| 4. Exercise the Rust planner | Introduce the private adapter in a candidate build. Run the complete Python executor with Rust planning on disposable copies of recorded trees. Run the Python reference separately from the same starting snapshots. | Preserve behavior across entry points and upgrades in both directions. No live submission, new output file, changed schema or altered fixture. |
| 5. Expand recovery | Implement 5A, then regular rows in 5B, whole-product and NMS cases separately, then 5C. Repeat comparison and isolated execution for each. | Every new Rust branch has positive, negative and interruption coverage. No regression in earlier increments. |
| 6. Decide whether to ship | Test candidate native distributions and compiler-free fallbacks, audit new dependencies, rehearse rollback and assess maintenance cost. | Publish only when all compatibility checks hold and the new types eliminate a demonstrable class of mistakes. Otherwise keep the public package unchanged. |

**First change checklist**

- [ ] Add a recorder around `invalidate_step`, `cache.load_failure_records`,
  `pipeline.require_no_live_jobs` and `pipeline.run` in dispatcher tests. Verify call
  order and exact plan fields. Keep separate tests that exercise the real lock and pipeline.
- [ ] For workflow lengths 1 through 8, check both whole-workflow actions and each
  legal target for the four scoped actions. This gives 160 normalized cases.
  Use a matching NMS step for each valid NMS target. Separately test omitted targets,
  name and number equivalents, no or multiple NMS steps, non-NMS targets, unknown
  names, boolean selectors and invalid types. Exercise the same errors through public
  entry points. Preserve action metadata and handler coverage.
- [ ] Add explicit expected rows independent of the code under test. Exercise all
  four modes, three policies, both survivor outcomes and empty or pending ledgers.
  Assert forbidden reads by making the reader fail if called. Include the case
  where an eligible ledger read itself fails.
- [ ] Add three-step checks for non-final targets, a broken prefix, a broken tail,
  halted output already summarized and an empty survivor set. Compare the sequence
  of effects, including calls that must be absent. Existing sorted submission checks
  alone cannot detect reordering.

## 7. Verification and release controls

### Compare without duplicating work

Capture facts once at the Python decision site in tests. Give independent copies of those
values to both planners. Compare their answers before a single Python executor acts.
On mismatch, fail the test and report the case, ordered inputs, expected result and
actual result. Exclude credentials, user paths and raw scientific payloads. Never call
each planner's executor on the same tree. Never use a live scheduler or paid provider
to settle a comparison.

For the later isolated execution tests, compare logical job traces, including which
structures were submitted, skipped, archived or retried. Fix the completion sequence
in deterministic tests. For deliberately shuffled completions compare required ordering
constraints, lineage and final outputs. Compare report text, normalized log events,
exception classes, error strings, return codes, files added or removed, and files
that must retain identity. Compare deterministic files byte for byte. Compare array
values, shapes, dtypes and pairing digests for archives with varying container metadata.
Allow only specifically documented differences such as temporary roots, timestamps and
process IDs. Never normalize a structure ID, fingerprint, retry count or energy away.

| Risk | Existing tests to extend | Additional proof |
| --- | --- | --- |
| Incorrect action scope | [Recovery](../tests/test_recovery.py), [pipeline](../tests/test_pipeline.py), [CLI](../tests/test_cli.py) | Capture the exact discard list, default, overrides, tail and preflight set. Verify refusal on a live job before any discard. |
| Lost or repeated work | [Step](../tests/test_step.py), [lifecycle](../tests/test_lifecycle.py), [cache](../tests/test_cache.py) | Interrupt after archive, manifest stamp, failure recording, array replacement, cache commit and before ledger cleanup. Run resume twice. Check which jobs remain due each time. |
| Wrong product or child | [Artifact steps](../tests/test_step_artifact.py), [NMS](../tests/test_nms.py) | Exercise stale, unknown and matching evidence, changed criteria versus changed searches, interrupted promotions and mixed fan-out. |
| Compatibility with existing data | [Replay](../tests/test_e2e_replay.py), [relocation](../tests/test_e2e_relocate.py) | Use separate copies for Python → Rust → Python and the reverse. Include interrupted trees. Fail on unexplained differences instead of re-recording the fixtures. |
| Layer or interface drift | [Boundaries](../tests/test_package_boundaries.py), [agent tools](../tests/test_agent_tools.py), [GUI](../tests/test_gui.py), [MCP](../tests/test_mcp_server.py) | Verify identical action descriptions, target rules, refusal messages and status. Keep Rust free of engine discovery, cache I/O and scheduler access. |

From the repository root, the initial Python regression set is

```bash
python -m pytest -q tests/test_recovery.py tests/test_step.py tests/test_pipeline.py \
  tests/test_lifecycle.py tests/test_step_artifact.py tests/test_nms.py tests/test_cache.py \
  tests/test_e2e_replay.py tests/test_e2e_relocate.py tests/test_package_boundaries.py
```

At the baseline revision, those ten files passed 757 tests on Python 3.12.3. A separate
handler probe checked the 160 normalized inputs and equivalent selectors with pipeline
execution and invalidation mocked. These establish a Python baseline. Rust parity is
still to be demonstrated. Do not hard-code a test-count threshold.

After change 2, run these commands from `rust/` for the pure crate. Pin a tested stable
toolchain in CI, declare the supported Rust version and commit the lockfile. Build the
binding and run its Python comparison suite separately in change 3.

```bash
cargo fmt --all -- --check
cargo clippy --locked --all-targets -p chemrefine-core -- -D warnings
cargo test --locked -p chemrefine-core
cargo test --release --locked -p chemrefine-core
```

Keep the existing [contributor gates](../CONTRIBUTING.md), including strict mypy,
docstrings, aggregate line and branch coverage, and [mutation checks](../scripts/mutation_gate.py).
That script edits exact Python snippets in a scratch copy. When a predicate moves,
update its test and mutation together. Require failing tests for equivalent Rust
mutations, including enabling cache-only submission or halt, retrying unreadable
outputs, overlooking policy changes and moving the NMS stamp too early. A Rust build
failure is not evidence that a behavioral test caught a mutation.

### Installation, rollout and rollback

1. **Keep the current distribution intact during the trial.** Preserve
   [Hatchling and the source distribution allowlist](../pyproject.toml). Keep native
   comparison tests under `rust/` so the Python suite still runs from the source
   archive and mutation scratch copy. Keep experimental wheels outside `dist/`.
   Avoid a new platform-marked base dependency that could affect
   [managed backend selection](../src/chemrefine/engines/_provision.py).
2. **Test candidate packages separately.** Build matching platform wheels containing
   the private extension for tested targets. Retain the same-version pure Python wheel
   and compiler-free source/editable path. Test clean installs, upgrades, downgrades,
   no-native installations, isolated workers and offline wheel installs across the
   existing Python 3.11–3.14 matrix. Check the selected implementation explicitly in
   tests. Keep version/help startup independent of Rust. Existing smoke jobs install
   `dist/*.whl`. Stage one compatible wheel per smoke test and add a separate resolver
   test with both wheel types available. Verify release artifact
   selection, metadata, attestations, dependency inventory and checksums in
   [CI](../.github/workflows/ci.yml), [release checks](../scripts/release-check.sh)
   and [publishing](../.github/workflows/publish.yml) before any public build.
3. **Select once per run.** For candidate builds, use the packaged, version-matched
   binding only. If unavailable or incompatible at selection, choose Python before
   any plan-dependent effect. Require the native test job to fail on fallback.
   Keep the same selection throughout nested calls without a user-facing toggle.
   Never replay a partially executed action after an unexpected native failure.
   Use the existing Python failure boundary, release resources and leave the tree
   recoverable. A new user-visible error on a supported case blocks rollout.
4. **Rehearse rollback.** Run a Python-only build against a copy of each interrupted
   candidate tree. Verify ordinary recovery, no manual edits, no extra submission
   and identical output. If a mismatch escapes, stop native releases and issue a
   Python-only patch through the existing release path. Preserve the user's tree.
   No automatic cache purge, re-run or repair command.

**Decision at the end of the trial.** Require zero unexplained behavior differences,
successful rollback and named maintainers for both the Rust core and Python fallback.
Use one shared set of contract cases for all subsequent behavior changes. If maintaining
two implementations costs more than the defects the Rust model prevents, retain the
Python implementation and its stronger tests. Keep locking, provider journals,
resource accounting and scientific type migrations out of this rollout. Each needs its
own evidence and compatibility plan.
